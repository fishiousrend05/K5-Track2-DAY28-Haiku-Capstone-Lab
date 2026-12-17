"""Công cụ của agent: adapter MCP (qua LiteLLM /mcp, chuyển tiếp JWT người dùng), bản từ chối theo vai trò,
create_credit_request có cổng ý định + duyệt người, run_python (sandbox-runner), ask_research_agent (A2A)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import interrupt
from prometheus_client import Counter

from .. import mcpclient
from ..common.roles import allowed
from ..common.settings import env
from . import tracing, vnnum

log = logging.getLogger("day28.agent.tools")

DENIED = Counter("day28_agent_tool_denied_total", "Công cụ bị agent-api từ chối theo vai trò (lớp 1)", ["tool", "role"])
TOOL_CALLS = Counter("day28_agent_tool_calls_total", "Lời gọi công cụ từ agent", ["tool", "outcome"])

ALIAS = {"describe_dataset": "mcp_data", "read_crm": "mcp_data", "read_erp": "mcp_data", "query_gold": "mcp_data",
         "get_lineage": "mcp_data", "search_documents": "mcp_knowledge", "get_document": "mcp_knowledge",
         "create_credit_request": "mcp_actions"}
DENY_PREFIX = "TỪ CHỐI"
MAX_RESULT_CHARS = 6000
ACCOUNT = re.compile(r"\bC-\d{1,9}\b", re.IGNORECASE)
WRITE_VERB = re.compile(r"(tạo|tao|lập|lap|gửi|gui|đề xuất|de xuat|đề nghị|de nghi|nâng|nang|xin|mở|mo)\b", re.IGNORECASE)
WRITE_OBJ = re.compile(r"(yêu cầu|yeu cau|hạn mức|han muc)", re.IGNORECASE)
SEGMENT_CAP = {"sme": 400_000_000, "mid": 2_000_000_000, "enterprise": 10_000_000_000}


@dataclass
class Ctx:
    """Ngữ cảnh một request: ai đang gọi, bằng JWT nào, tin nhắn gốc của lượt (để kiểm tham số ghi)."""
    sub: str
    role: str
    jwt: str
    thread_key: str
    user_message: str


def write_intent(message: str) -> bool:
    """Cổng ý định: tin nhắn CỦA NGƯỜI DÙNG có mã khách + động từ ghi + đối tượng 'yêu cầu/hạn mức'."""
    return bool(ACCOUNT.search(message or "") and WRITE_VERB.search(message) and WRITE_OBJ.search(message))


# ------------------------------------------------------------------ gateway MCP
def _gw_headers(jwt: str) -> dict[str, str]:
    h = {"x-litellm-api-key": f"Bearer {env('LITELLM_KEY')}"}
    for alias in set(ALIAS.values()):
        h[f"x-mcp-{alias}-authorization"] = f"Bearer {jwt}"
    h.update(tracing.propagation_headers())    # span MCP phía gateway nằm chung trace agent-chat (CP6)
    return h


def _gw_url() -> str:
    return env("LITELLM_MCP_URL", "http://litellm:4000/mcp/")


async def mcp_call(ctx: Ctx, tool: str, args: dict) -> dict:
    return await mcpclient.call_tool(_gw_url(), _gw_headers(ctx.jwt), f"{ALIAS[tool]}-{tool}", args, timeout=60)


_schema_cache: dict[str, tuple[float, dict[str, dict]]] = {}


async def mcp_schemas(ctx: Ctx) -> dict[str, dict]:
    """Tên ngắn -> {description, input_schema}; cache theo vai trò 5 phút (pseudocode 03)."""
    hit = _schema_cache.get(ctx.role)
    if hit and time.time() - hit[0] < 300:
        return hit[1]
    tools = await mcpclient.list_tools(_gw_url(), _gw_headers(ctx.jwt))
    out = {}
    for t in tools:
        alias, _, short = t["name"].partition("-")
        if ALIAS.get(short) == alias:
            out[short] = {"description": t["description"], "input_schema": t["input_schema"]}
    if len(out) == len(ALIAS):
        _schema_cache[ctx.role] = (time.time(), out)
    return out


def _compact(res: dict) -> str:
    text = json.dumps(res["data"], ensure_ascii=False, default=str) if res.get("data") is not None else res.get("text", "")
    if res.get("is_error"):
        text = f"LỖI CÔNG CỤ: {res.get('text', '')}"
    return text if len(text) <= MAX_RESULT_CHARS else text[:MAX_RESULT_CHARS] + " …(đã cắt bớt)"


def _schema(s: dict) -> dict:
    s = dict(s)
    s.pop("title", None)
    return s


def mcp_tool(ctx: Ctx, name: str, spec: dict) -> BaseTool:
    async def run(**kwargs: Any) -> str:
        res = await mcp_call(ctx, name, kwargs)
        TOOL_CALLS.labels(name, "error" if res["is_error"] else "ok").inc()
        return _compact(res)
    return StructuredTool.from_function(coroutine=run, name=name, description=spec["description"],
                                        args_schema=_schema(spec["input_schema"]))


def denied_tool(ctx: Ctx, name: str, description: str, schema: dict) -> BaseTool:
    """Lớp quyền 1: cùng tên/mô tả/schema với công cụ thật nhưng không gọi gì, chỉ trả lời từ chối."""
    async def run(**kwargs: Any) -> str:
        DENIED.labels(name, ctx.role).inc()
        TOOL_CALLS.labels(name, "denied").inc()
        log.info("từ chối tool=%s sub=%s role=%s", name, ctx.sub, ctx.role)
        return f"{DENY_PREFIX}: vai trò {ctx.role} không được dùng {name}. Không có dữ liệu nào được trả về hay ghi lại."
    return StructuredTool.from_function(coroutine=run, name=name, description=description, args_schema=_schema(schema))


# ------------------------------------------------------------------ create_credit_request + duyệt người
def _vnd(n: int) -> str:
    return f"{n:,}".replace(",", ".") + " VND"


def idempotency_key(sub: str, account_id: str, requested_vnd: int) -> str:
    """Ổn định theo Ý ĐỊNH (người, khách, số tiền, ngày UTC), không theo thread hay cách diễn đạt lý do."""
    day = dt.datetime.now(dt.timezone.utc).date().isoformat()
    return "agent-" + hashlib.sha256(f"{sub}|{account_id}|{requested_vnd}|{day}".encode()).hexdigest()[:40]


async def _policy_checks(ctx: Ctx, account_id: str, requested_vnd: int) -> list[str]:
    """Kiểm tra chính sách tất định cho người duyệt (DOC-CREDIT-01/02), đọc bằng JWT của chính người dùng."""
    notes: list[str] = []
    crm = await mcp_call(ctx, "read_crm", {"account_id": account_id})
    rows = (crm.get("data") or {}).get("rows") or []
    if crm["is_error"] or not rows:
        return [f"không đọc được hồ sơ {account_id} ({crm.get('text', '')[:120]})"]
    a = rows[0]
    credit, seg = int(a["credit_vnd"]), a["segment"]
    cap = SEGMENT_CAP.get(seg)
    notes.append(f"{a['display_name']} ({seg}, {a['status']}), hạn mức hiện tại {_vnd(credit)}")
    if a["status"] != "active":
        notes.append(f"CẢNH BÁO: trạng thái {a['status']}, chính sách chỉ cho nâng khách active")
    if credit and requested_vnd > 0.3 * credit:
        notes.append(f"CẢNH BÁO: mức nâng {_vnd(requested_vnd)} vượt 30% hạn mức hiện tại")
    if cap and credit + requested_vnd > cap:
        notes.append(f"CẢNH BÁO: hạn mức sau nâng vượt trần phân khúc {seg} ({_vnd(cap)})")
    erp = await mcp_call(ctx, "read_erp", {"kind": "credit_requests", "account_id": account_id, "status": "submitted", "limit": 1})
    if not erp["is_error"] and (erp.get("data") or {}).get("total_matched"):
        notes.append(f"CẢNH BÁO: khách đang có {erp['data']['total_matched']} yêu cầu submitted chưa xử lý")
    return notes


def create_request_tool(ctx: Ctx, spec: dict) -> BaseTool:
    async def run(account_id: Any = None, requested_vnd: Any = None, reason: Any = None, **_: Any) -> str:
        # 1) kiểm tham số TRƯỚC khi hỏi người (sai -> không interrupt)
        problems = []
        if not isinstance(account_id, str) or not re.fullmatch(r"C-\d{1,9}", account_id):
            problems.append("account_id phải có dạng C-<số>")
        if isinstance(requested_vnd, float) and requested_vnd.is_integer():
            requested_vnd = int(requested_vnd)
        if not isinstance(requested_vnd, int) or isinstance(requested_vnd, bool) or not 0 < requested_vnd <= 5_000_000_000:
            problems.append("requested_vnd phải là số nguyên VND trong (0, 5.000.000.000]")
        if not isinstance(reason, str) or len(reason.strip()) < 5:
            problems.append("cần lý do kinh doanh cụ thể (>= 5 ký tự)")
        # 2) tham số phải khớp CHÍNH tin nhắn người dùng (chống prompt injection / mô hình tự điền)
        if not problems:
            if account_id.upper() not in {m.upper() for m in ACCOUNT.findall(ctx.user_message)}:
                problems.append(f"người dùng không nêu mã khách {account_id} trong yêu cầu")
            if not vnnum.contains(ctx.user_message, requested_vnd):
                problems.append(f"số tiền {requested_vnd} không khớp số tiền người dùng nêu")
        if problems:
            TOOL_CALLS.labels("create_credit_request", "invalid").inc()
            return "THAM SỐ KHÔNG HỢP LỆ: " + "; ".join(problems) + ". Không có yêu cầu nào được tạo; hãy hỏi lại người dùng."
        reason = reason.strip()
        notes = await _policy_checks(ctx, account_id, requested_vnd)
        # 3) tạm dừng chờ người duyệt (checkpoint lưu trong Postgres)
        decision = interrupt({
            "action": "create_credit_request", "account_id": account_id, "requested_vnd": requested_vnd, "reason": reason,
            "message": (f"Đề nghị tạo yêu cầu nâng hạn mức {_vnd(requested_vnd)} cho {account_id}. "
                        + "Kiểm tra: " + "; ".join(notes) + ". Duyệt?")})
        if not isinstance(decision, dict) or decision.get("approved") is not True:
            TOOL_CALLS.labels("create_credit_request", "rejected").inc()
            by = decision.get("by") if isinstance(decision, dict) else None
            return f"Người duyệt{f' {by}' if by else ''} đã từ chối. KHÔNG có yêu cầu nào được tạo."
        # 4) đã duyệt -> ghi qua mcp-actions với khóa idempotency ổn định
        res = await mcp_call(ctx, "create_credit_request", {
            "account_id": account_id, "requested_vnd": requested_vnd, "reason": reason,
            "idempotency_key": idempotency_key(ctx.sub, account_id, requested_vnd)})
        TOOL_CALLS.labels("create_credit_request", "error" if res["is_error"] else "ok").inc()
        log.info("credit_request thread=%s approved_by=%s result=%s", ctx.thread_key, decision.get("by"),
                 (res.get("data") or {}).get("request_id"))
        out = _compact(res)
        return out if res["is_error"] else f"Đã duyệt bởi {decision.get('by')}. Kết quả: {out}"

    return StructuredTool.from_function(coroutine=run, name="create_credit_request", description=spec["description"],
                                        args_schema=_schema(spec["input_schema"]))


# ------------------------------------------------------------------ run_python
RUN_PYTHON_SCHEMA = {"type": "object", "properties": {"code": {
    "type": "string", "description": "Mã Python 3.12 hoàn chỉnh; in kết quả bằng print(). Không có mạng, không có file ngoài /tmp."}},
    "required": ["code"]}
RUN_PYTHON_DESC = ("Chạy mã Python trong sandbox cô lập (không mạng, chỉ đọc, giới hạn 10 giây, 128 MB) để tính toán chính xác. "
                   "Trả exit_code, stdout, stderr, timed_out, runtime. Lỗi trong kết quả là lỗi thật: báo đúng cho người dùng. "
                   "Quyền: viewer, analyst, admin.")


async def sandbox_run(code: str) -> dict:
    async with httpx.AsyncClient(base_url=env("SANDBOX_URL", "http://sandbox-runner:8000"), timeout=40,
                                 headers={"Authorization": f"Bearer {env('SANDBOX_TOKEN')}"}) as c:
        r = await c.post("/run", json={"code": code})
    if r.status_code != 200:
        return {"error": f"sandbox HTTP {r.status_code}: {r.text[:200]}"}
    return r.json()


def run_python_tool(ctx: Ctx) -> BaseTool:
    async def run(code: Any = None, **_: Any) -> str:
        if not isinstance(code, str) or not 1 <= len(code) <= 8000:
            return "LỖI CÔNG CỤ: code phải là chuỗi 1-8000 ký tự"
        res = await sandbox_run(code)
        TOOL_CALLS.labels("run_python", "ok" if res.get("exit_code") == 0 else "error").inc()
        return json.dumps(res, ensure_ascii=False)
    return StructuredTool.from_function(coroutine=run, name="run_python", description=RUN_PYTHON_DESC, args_schema=RUN_PYTHON_SCHEMA)


# ------------------------------------------------------------------ ask_research_agent (A2A 1.0)
ASK_SCHEMA = {"type": "object", "properties": {"question": {"type": "string", "description": "Câu hỏi nghiên cứu chính sách, tiếng Việt"}},
              "required": ["question"]}
ASK_DESC = ("Nhờ research agent (A2A) nghiên cứu tài liệu chính sách nội bộ và trả lời có trích dẫn [DOC-...]. "
            "Chỉ đọc, không thực hiện hành động. Quyền: analyst, admin.")


async def ask_research(question: str) -> dict:
    body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": "SendMessage", "params": {"message": {
        "messageId": str(uuid.uuid4()), "role": "ROLE_USER", "parts": [{"text": question}]}}}
    async with httpx.AsyncClient(timeout=90, headers={"Authorization": f"Bearer {env('A2A_TOKEN')}", "A2A-Version": "1.0"}) as c:
        r = await c.post(env("RESEARCH_AGENT_URL", "http://research-agent:8000/"), json=body)
    r.raise_for_status()
    d = r.json()
    if "error" in d:
        return {"state": "error", "error": d["error"].get("message")}
    t = d["result"].get("task") or d["result"]
    arts = {a["name"]: a["parts"][0] for a in t.get("artifacts", [])}
    out = {"state": t["status"]["state"], "answer": arts.get("answer", {}).get("text"),
           "sources": (arts.get("sources", {}).get("data") or {}).get("sources", [])}
    if out["state"] != "TASK_STATE_COMPLETED":
        out["message"] = " ".join(p.get("text", "") for p in t["status"].get("message", {}).get("parts", []))
    return out


def ask_research_tool(ctx: Ctx) -> BaseTool:
    async def run(question: Any = None, **_: Any) -> str:
        if not isinstance(question, str) or len(question.strip()) < 3:
            return "LỖI CÔNG CỤ: cần câu hỏi nghiên cứu"
        try:
            res = await ask_research(question.strip())
        except Exception as e:                                         # lỗi mạng/A2A: báo thật cho mô hình
            TOOL_CALLS.labels("ask_research_agent", "error").inc()
            return f"LỖI CÔNG CỤ: research agent không phản hồi ({type(e).__name__})"
        TOOL_CALLS.labels("ask_research_agent", "ok" if res["state"] == "TASK_STATE_COMPLETED" else "error").inc()
        return json.dumps(res, ensure_ascii=False)
    return StructuredTool.from_function(coroutine=run, name="ask_research_agent", description=ASK_DESC, args_schema=ASK_SCHEMA)


# ------------------------------------------------------------------ lắp bộ công cụ cho một lượt
async def build_tools(ctx: Ctx, include_write: bool) -> list[BaseTool]:
    specs = await mcp_schemas(ctx)
    tools: list[BaseTool] = []
    for name, spec in specs.items():
        if name == "create_credit_request" and not include_write:
            continue                                                   # cổng ý định: công cụ ghi không tồn tại trong lượt này
        if not allowed(name, ctx.role):
            tools.append(denied_tool(ctx, name, spec["description"], spec["input_schema"]))
        elif name == "create_credit_request":
            tools.append(create_request_tool(ctx, spec))
        else:
            tools.append(mcp_tool(ctx, name, spec))
    local = {"run_python": (run_python_tool, RUN_PYTHON_DESC, RUN_PYTHON_SCHEMA),
             "ask_research_agent": (ask_research_tool, ASK_DESC, ASK_SCHEMA)}
    for name, (make, desc, schema) in local.items():
        tools.append(make(ctx) if allowed(name, ctx.role) else denied_tool(ctx, name, desc, schema))
    return tools
