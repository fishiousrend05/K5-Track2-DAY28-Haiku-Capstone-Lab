"""agent-api (cổng 28101): hội thoại có công cụ, bộ nhớ Postgres, duyệt người, sandbox, A2A.

    uvicorn day28.agent.api:app --host 0.0.0.0 --port 8000
Mọi đường trừ /health, /metrics, /auth/login cần `Authorization: Bearer <JWT>` (lớp quyền 1, tự verify).
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import Response
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, Field

from ..common import jwt
from ..common.auth import token_matches
from ..common.roles import TOOL_ROLES, allowed
from ..common.settings import env
from . import graph, tools, tracing
from .prompt import NUDGE

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
for noisy in ("httpx", "httpx2", "mcp", "openai", "uvicorn.access"):
    logging.getLogger(noisy).setLevel(logging.WARNING)
log = logging.getLogger("day28.agent")

CHATS = Counter("day28_agent_chats_total", "Lượt /chat và /chat/resume theo kết quả", ["outcome"])
CHAT_SECONDS = Histogram("day28_agent_chat_seconds", "Thời gian một lượt chat", buckets=(1, 2, 5, 10, 20, 30, 60, 90, 120))
LOGIN_FAIL = Counter("day28_agent_login_failures_total", "Đăng nhập sai")
CHAT_TIMEOUT = 120
THREAD_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
WRITE_TOOLS = {"create_credit_request"}

state: dict[str, Any] = {}
locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)


@asynccontextmanager
async def lifespan(_: FastAPI):
    pool = AsyncConnectionPool(
        conninfo=f"host={env('PGHOST', 'postgres')} dbname=agent user=agent_state password={env('AGENT_DB_PASSWORD')} connect_timeout=5",
        min_size=1, max_size=6, open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
    await pool.open(wait=True, timeout=30)
    saver = AsyncPostgresSaver(pool)
    await saver.setup()
    state["saver"] = saver
    tracing.client()                                   # khởi tạo Langfuse (tùy chọn) ngay lúc khởi động
    log.info("agent-api sẵn sàng (checkpoint Postgres db=agent)")
    yield
    tracing.shutdown()                                 # đẩy nốt span còn trong bộ đệm
    await pool.close()


app = FastAPI(title="vin-day28 agent-api", version="1.0", lifespan=lifespan)


# ------------------------------------------------------------------ xác thực (lớp 1)
def claims_dep(authorization: str | None = Header(default=None)) -> dict:
    try:
        c = jwt.from_header(authorization)
    except jwt.AuthError as e:
        raise HTTPException(e.status, str(e)) from None
    if c["role"] == "research":                      # token của research-agent không dùng cho agent-api
        raise HTTPException(403, "vai trò research không dùng agent-api")
    c["_raw"] = authorization[7:].strip()
    return c


Claims = Depends(claims_dep)


class LoginReq(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)


class ChatReq(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    thread_id: str | None = None


class ResumeReq(BaseModel):
    thread_id: str
    approve: bool


class ToolReq(BaseModel):
    tool: str
    args: dict = Field(default_factory=dict)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/metrics")
def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/auth/login")
async def login(req: LoginReq) -> dict:
    users = {"analyst": (env("ANALYST_PASSWORD"), "analyst"), "viewer": (env("VIEWER_PASSWORD"), "viewer")}
    want = users.get(req.username)
    # so sánh hằng thời gian kể cả khi user không tồn tại (không lộ user nào có thật)
    ok = token_matches(req.password, want[0] if want else uuid.uuid4().hex) and want is not None
    if not ok:
        LOGIN_FAIL.inc()
        await asyncio.sleep(0.3)
        raise HTTPException(401, "sai tên đăng nhập hoặc mật khẩu")
    return {"access_token": jwt.issue(req.username, want[1], ttl=3600), "token_type": "bearer", "role": want[1]}


# ------------------------------------------------------------------ hội thoại
def _ctx(c: dict, thread_key: str, message: str) -> tools.Ctx:
    return tools.Ctx(sub=c["sub"], role=c["role"], jwt=c["_raw"], thread_key=thread_key, user_message=message)


def _thread(c: dict, thread_id: str | None) -> tuple[str, str]:
    tid = thread_id or uuid.uuid4().hex[:16]
    if not THREAD_ID.match(tid):
        raise HTTPException(422, "thread_id chỉ gồm chữ, số, . _ - (1-64 ký tự)")
    return tid, f"{c['sub']}:{tid}"


async def _agent(ctx: tools.Ctx, include_write: bool):
    ts = await tools.build_tools(ctx, include_write)
    # traceparent của span đang chạy -> LiteLLM ghép generation phía gateway vào cùng trace (CP6 I12)
    return graph.make_agent(ts, ctx.sub, ctx.thread_key, state["saver"], headers=tracing.propagation_headers())


async def _respond(agent, cfg: dict, result: dict, thread_id: str, ctx: tools.Ctx) -> dict:
    if result.get("__interrupt__"):
        msgs = (await agent.aget_state(cfg)).values.get("messages", [])
        s = graph.summarize_turn(msgs)
        return {"thread_id": thread_id, "status": "approval_required", "answer": "", "tool_calls": s["tool_calls"],
                "denied_tools": s["denied_tools"], "interrupt": result["__interrupt__"][0].value}
    s = graph.summarize_turn(result["messages"])
    if not s["answer"]:                                    # mô hình dùng hết token cho suy luận: nhắc tổng hợp 1 lần
        result = await asyncio.wait_for(agent.ainvoke({"messages": [HumanMessage(NUDGE)]}, cfg), CHAT_TIMEOUT)
        s2 = graph.summarize_turn(result["messages"])
        s["answer"] = s2["answer"] or "Xin lỗi, tôi chưa tạo được câu trả lời. Vui lòng hỏi lại."
    return {"thread_id": thread_id, "status": "done", **s}


async def _run(kind: str, c: dict, key: str, message: str, go) -> dict:
    """Chạy một lượt trong một trace Langfuse "agent-chat" (no-op nếu tắt trace); đếm metrics; đổi lỗi thành HTTP."""
    t0 = time.perf_counter()
    with tracing.chat_trace(sub=c["sub"], role=c["role"], thread_key=key, message=message, kind=kind) as tr:
        try:
            out = await go(tr)
        except asyncio.TimeoutError:
            CHATS.labels("error").inc()
            tr.end({"status": "error", "error": "timeout"})
            raise HTTPException(504, "quá thời gian xử lý") from None
        except HTTPException as e:
            tr.end({"status": "rejected", "http": e.status_code})
            raise
        except Exception as e:
            CHATS.labels("error").inc()
            tr.end({"status": "error", "error": type(e).__name__})
            if "RateLimit" in type(e).__name__:          # đã thử lại 8 lần mà nhà cung cấp LLM vẫn từ chối
                log.warning("%s: LLM rate limit sau khi thử lại", kind)
                raise HTTPException(503, "nhà cung cấp mô hình từ chối (429: giới hạn tốc độ hoặc đã hết hạn mức quota); thử lại sau",
                                    headers={"Retry-After": "20"}) from None
            log.exception("%s lỗi", kind)
            raise HTTPException(502, f"lỗi khi chạy agent ({type(e).__name__})") from None
        finally:
            CHAT_SECONDS.observe(time.perf_counter() - t0)
        tr.end({k: out[k] for k in ("status", "answer", "tool_calls", "denied_tools", "interrupt") if k in out})
    CHATS.labels(out["status"]).inc()
    return out


@app.post("/chat")
async def chat(req: ChatReq, c: dict = Claims) -> dict:
    thread_id, key = _thread(c, req.thread_id)

    async def go(tr: tracing.Trace) -> dict:
        cfg = graph.config(key, tr.callbacks)
        async with locks[key]:
            # thread đang chờ duyệt mà người dùng gửi tin mới -> hủy hành động đang chờ (không ghi gì)
            probe = await _agent(_ctx(c, key, ""), include_write=True)
            st = await probe.aget_state(cfg)
            if graph.pending_interrupts(st):
                orig = graph.last_user_message(st.values.get("messages", []))
                prev = await _agent(_ctx(c, key, orig), include_write=True)
                await asyncio.wait_for(prev.ainvoke(Command(resume={"approved": False, "by": "hệ thống (người dùng gửi yêu cầu mới)"}), cfg),
                                       CHAT_TIMEOUT)
            ctx = _ctx(c, key, req.message)
            agent = await _agent(ctx, include_write=tools.write_intent(req.message))
            result = await asyncio.wait_for(agent.ainvoke({"messages": [HumanMessage(req.message)]}, cfg), CHAT_TIMEOUT)
            out = await _respond(agent, cfg, result, thread_id, ctx)
            log.info("chat sub=%s role=%s thread=%s status=%s tools=%s denied=%s", c["sub"], c["role"], thread_id,
                     out["status"], out["tool_calls"], out["denied_tools"])
            return out

    return await _run("chat", c, key, req.message, go)


@app.post("/chat/resume")
async def resume(req: ResumeReq, c: dict = Claims) -> dict:
    if c["role"] not in ("analyst", "admin"):                  # kiểm vai trò TRƯỚC khi tra thread
        raise HTTPException(403, f"vai trò {c['role']} không được duyệt hành động")
    thread_id, key = _thread(c, req.thread_id)

    async def go(tr: tracing.Trace) -> dict:
        cfg = graph.config(key, tr.callbacks)
        async with locks[key]:
            probe = await _agent(_ctx(c, key, ""), include_write=True)
            st = await probe.aget_state(cfg)
            if not graph.pending_interrupts(st):
                raise HTTPException(409, "thread không có hành động nào đang chờ duyệt")
            ctx = _ctx(c, key, graph.last_user_message(st.values.get("messages", [])))
            agent = await _agent(ctx, include_write=True)
            result = await asyncio.wait_for(
                agent.ainvoke(Command(resume={"approved": req.approve, "by": c["sub"]}), cfg), CHAT_TIMEOUT)
            out = await _respond(agent, cfg, result, thread_id, ctx)
            log.info("resume sub=%s thread=%s approve=%s status=%s", c["sub"], thread_id, req.approve, out["status"])
            return out

    return await _run("resume", c, key, f"[duyệt: {'đồng ý' if req.approve else 'từ chối'}]", go)


@app.get("/threads/{thread_id}")
async def thread(thread_id: str, c: dict = Claims) -> dict:
    _, key = _thread(c, thread_id)
    agent = await _agent(_ctx(c, key, ""), include_write=True)
    st = await agent.aget_state(graph.config(key))
    msgs = (st.values or {}).get("messages", []) if st else []
    if not msgs:
        raise HTTPException(404, "không có thread này")           # thread của người khác cũng là 404
    def brief(m) -> dict:
        d = {"role": {HumanMessage: "user", AIMessage: "assistant", ToolMessage: "tool"}.get(type(m), type(m).__name__),
             "content": graph.text_of(m)[:300]}
        if isinstance(m, AIMessage) and m.tool_calls:
            d["tool_calls"] = [tc["name"] for tc in m.tool_calls]
        if isinstance(m, ToolMessage):
            d["name"] = m.name
        return d
    return {"thread_id": thread_id, "messages": len(msgs), "checkpoint_id": st.config["configurable"].get("checkpoint_id"),
            "pending_approval": bool(graph.pending_interrupts(st)), "last": [brief(m) for m in msgs[-6:]]}


# ------------------------------------------------------------------ gọi công cụ trực tiếp (bộ test đối chiếu sự thật)
@app.post("/tools/call")
async def tools_call(req: ToolReq, c: dict = Claims) -> dict:
    if req.tool not in TOOL_ROLES:
        raise HTTPException(404, f"không có công cụ {req.tool}")
    if not allowed(req.tool, c["role"]):
        tools.DENIED.labels(req.tool, c["role"]).inc()
        raise HTTPException(403, f"vai trò {c['role']} không được dùng {req.tool}")
    if req.tool in WRITE_TOOLS:
        raise HTTPException(409, "hành động ghi phải đi qua /chat và được người có thẩm quyền duyệt")
    if req.tool == "run_python":
        return {"tool": req.tool, "result": await tools.sandbox_run(str(req.args.get("code", "")))}
    if req.tool == "ask_research_agent":
        return {"tool": req.tool, "result": await tools.ask_research(str(req.args.get("question", "")))}
    res = await tools.mcp_call(_ctx(c, "tools-call", ""), req.tool, req.args)
    if res["is_error"]:
        code = 403 if "403 forbidden" in res["text"] else 422
        raise HTTPException(code, res["text"][:500])
    return {"tool": req.tool, "result": res["data"]}


@app.get("/internal/sandbox-metrics")
async def sandbox_metrics() -> Response:
    """Prometheus scrape sandbox-runner QUA đây (runner chỉ ở sandbox-net, CP6 I4). Runner lỗi -> 502 -> up=0."""
    try:
        async with httpx.AsyncClient(timeout=5) as cl:
            r = await cl.get(env("SANDBOX_URL", "http://sandbox-runner:8000") + "/metrics")
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise HTTPException(502, f"sandbox-runner không trả metrics ({type(e).__name__})") from None
    return Response(r.content, media_type=r.headers.get("content-type", CONTENT_TYPE_LATEST))


@app.get("/sandbox/probe")
async def sandbox_probe(c: dict = Claims) -> dict:
    async with httpx.AsyncClient(base_url=env("SANDBOX_URL", "http://sandbox-runner:8000"), timeout=30,
                                 headers={"Authorization": f"Bearer {env('SANDBOX_TOKEN')}"}) as cl:
        r = await cl.get("/probe")
    if r.status_code != 200:
        raise HTTPException(502, f"sandbox-runner HTTP {r.status_code}")
    return r.json()
