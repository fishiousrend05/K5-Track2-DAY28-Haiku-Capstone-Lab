#!/usr/bin/env python3
"""Demo end-to-end (rubric F): đổi CRM -> Gold tăng version -> hỏi agent -> tạo yêu cầu -> duyệt -> trace.

    make demo                 chạy liền, ghi evidence/cp7-demo.txt
    make demo DEMO_PAUSE=1    dừng chờ Enter giữa các bước (trình bày trực tiếp)

Chạy lại được nhiều lần: mỗi lần chọn một khách mid đang hoạt động, đổi hạn mức +/- 50 triệu (luôn trong trần
phân khúc 2 tỉ nên contract cho qua), không cần dọn.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import os
import random
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "acceptance"))
import run as acc  # noqa: E402  (dùng chung login/chat/resume/sql của bộ test chấp nhận)

PIPE = os.environ.get("PIPELINE_URL", "http://127.0.0.1:28116")
GRAFANA = os.environ.get("GRAFANA_URL", "http://127.0.0.1:28105")
PAUSE = os.environ.get("DEMO_PAUSE") == "1" and sys.stdin.isatty()
CAP_MID = 2_000_000_000
LINES: list[str] = []
T0 = time.time()


def say(msg: str = "") -> None:
    print(msg, flush=True)
    LINES.append(msg)


def step(n: int, title: str) -> None:
    if PAUSE and n > 1:
        input("   (Enter để sang bước tiếp) ")
    say(f"\n[{n}/7] {title}   (+{time.time() - T0:.0f}s)")


def pipe(path: str) -> dict:
    req = urllib.request.Request(PIPE + path, headers={"Authorization": f"Bearer {acc.ENV['PIPELINE_TOKEN']}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def langfuse(path: str) -> dict:
    tok = base64.b64encode(f"{acc.ENV['LANGFUSE_PUBLIC_KEY']}:{acc.ENV['LANGFUSE_SECRET_KEY']}".encode()).decode()
    req = urllib.request.Request(acc.LANGFUSE + path, headers={"Authorization": f"Basic {tok}"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def short(text: str, n: int = 600) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[:n] + " …"


def main() -> int:
    stamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    say(f"# Demo end-to-end Day28 · {stamp}")
    analyst = acc.login("analyst")
    thread = f"demo-{int(time.time())}"

    # 1. trạng thái trước
    step(1, "Chọn một khách và đọc trạng thái hiện tại")
    rows = acc.sql("select id, display_name, credit_vnd from crm.accounts where status='active' and segment='mid' order by id")
    aid, name, credit = random.choice(rows)
    credit = int(credit)
    gv0 = int(pipe("/publication")["gold_version"])
    f0 = pipe(f"/facts/{aid}")
    say(f"    khách {aid} ({name}), phân khúc mid (trần {acc.fmt_vnd(CAP_MID)} đ)")
    say(f"    CRM credit_vnd = {acc.fmt_vnd(credit)} đ · Gold /facts credit_vnd = {acc.fmt_vnd(int(f0['credit_vnd']))} đ · gold_version = {gv0}")

    # 2. đổi nguồn
    step(2, "Đổi hạn mức trong CRM (Postgres nguồn, đi qua CDC)")
    new = credit + 50_000_000 if credit + 50_000_000 <= CAP_MID else credit - 50_000_000
    acc.sql(f"update crm.accounts set credit_vnd = {new} where id = '{aid}'")
    t_upd = time.time()
    say(f"    UPDATE crm.accounts SET credit_vnd = {acc.fmt_vnd(new)} WHERE id = '{aid}'")

    # 3. chờ Gold
    step(3, "Chờ Debezium -> Kafka -> Bronze -> Silver -> contract -> Gold công bố")
    f1, gv1 = None, gv0
    while time.time() - t_upd < 300:
        f1 = pipe(f"/facts/{aid}")
        gv1 = int(f1["gold_version"])
        if int(f1["credit_vnd"]) == new and gv1 > gv0:
            break
        time.sleep(3)
    else:
        say(f"    THẤT BẠI: sau 300s /facts/{aid} vẫn là {f1}")
        return finish(False)
    say(f"    gold_version {gv0} -> {gv1}, /facts/{aid} credit_vnd = {acc.fmt_vnd(new)} đ sau {time.time() - t_upd:.0f}s")
    lin = pipe("/publication")
    say(f"    bản công bố: gold_version={lin.get('gold_version')} published_at={lin.get('published_at')}")

    # 4. hỏi agent
    step(4, "Analyst hỏi agent về số liệu đã công bố trên Gold")
    q = (f"Theo dữ liệu đã công bố trên Gold, hạn mức tín dụng của khách {aid} là bao nhiêu "
         f"và số liệu đó thuộc gold_version nào?")
    say(f"    hỏi: {q}")
    r = acc.chat(analyst, q, thread)
    ok_num = acc.vnnum.contains(r["answer"], new)
    ok_ver = str(gv1) in r["answer"]
    say(f"    công cụ: {r['tool_calls']} (đọc Gold qua query_gold: {'query_gold' in r['tool_calls']})")
    say(f"    trả lời: {short(r['answer'])}")
    say(f"    có số mới {acc.fmt_vnd(new)}: {ok_num} · nêu gold_version {gv1}: {ok_ver}")

    # 5. tạo yêu cầu
    step(5, "Đề xuất nâng hạn mức: agent dừng chờ người duyệt, chưa ghi ERP")
    before = {x[0] for x in acc.sql(f"select id from erp.credit_requests where account_id='{aid}'")}
    ask = f"Tạo yêu cầu nâng hạn mức 30 triệu cho khách {aid}, lý do: khách mở thêm chi nhánh mới."
    say(f"    hỏi: {ask}")
    r2 = acc.chat(analyst, ask, thread)
    say(f"    status = {r2['status']} · interrupt = {json.dumps(r2.get('interrupt'), ensure_ascii=False)}")
    pending_ok = r2["status"] == "approval_required" and not acc.new_requests_since_ids(aid, before)
    say(f"    chưa có dòng mới trong erp.credit_requests: {pending_ok}")

    # 6. duyệt
    step(6, "Người có quyền duyệt -> ghi ERP đúng 1 dòng (idempotent)")
    code, d = acc.resume(analyst, thread, True)
    rows6 = acc.new_requests_since_ids(aid, before)
    say(f"    POST /chat/resume approve=true -> {code}, status = {d.get('status')}")
    say(f"    trả lời: {short(d.get('answer', ''), 300)}")
    say(f"    dòng mới trong erp.credit_requests: {rows6}")
    created_ok = code == 200 and len(rows6) == 1 and rows6[0][0] in d.get("answer", "")

    # 7. trace
    step(7, "Trace Langfuse của cuộc hội thoại (agent -> công cụ -> LiteLLM, nối bằng traceparent)")
    sid = urllib.parse.quote(f"analyst:{thread}", safe="")
    traces, deadline = [], time.time() + 120
    while time.time() < deadline:
        traces = langfuse(f"/api/public/traces?sessionId={sid}&limit=10").get("data", [])
        if len(traces) >= 3:                              # 3 lượt: hỏi, tạo yêu cầu, duyệt
            break
        time.sleep(5)
    project = langfuse("/api/public/projects")["data"][0]["id"]
    trace_ok = bool(traces)
    say(f"    session analyst:{thread}: {len(traces)} trace")
    say(f"    danh sách session: {acc.LANGFUSE}/project/{project}/sessions/{sid}")
    for t in sorted(traces, key=lambda x: x.get("timestamp", "")):
        obs = langfuse(f"/api/public/traces/{t['id']}").get("observations", [])
        root = next((o["id"] for o in obs if o.get("name") == "agent-chat"), None)
        tools = sorted({o["name"] for o in obs if o.get("type") == "TOOL"})
        gw = [o for o in obs if o.get("name") == "litellm_request"]
        nested = sum(1 for o in gw if o.get("parentObservationId") == root)
        tags = ",".join(t.get("tags") or [])
        say(f"    - {t['name']} [{tags}] {len(obs)} span; công cụ {tools}; "
            f"span LiteLLM {len(gw)} (con của agent-chat: {nested})")
        say(f"      {acc.LANGFUSE}/project/{project}/traces/{t['id']}")
    say(f"    Grafana: {GRAFANA}/d/day28-overview")

    return finish(ok_num and ok_ver and pending_ok and created_ok and trace_ok)


def finish(ok: bool) -> int:
    say(f"\nKẾT QUẢ DEMO: {'ĐẠT' if ok else 'CHƯA ĐẠT'} sau {time.time() - T0:.0f}s")
    out = ROOT / "evidence" / "cp7-demo.txt"
    out.write_text("\n".join(LINES) + "\n", encoding="utf-8")
    print(f"(đã ghi {out.relative_to(ROOT)})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
