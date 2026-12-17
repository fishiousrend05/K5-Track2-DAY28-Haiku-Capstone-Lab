"""Client MCP (streamable HTTP) dùng chung: research-agent, bộ verify và agent-api (CP5).

    python -m day28.mcpclient --url http://mcp-data:8000/mcp --bearer-env TOKEN list
    python -m day28.mcpclient --url http://litellm:4000/mcp/ -H "x-litellm-api-key: Bearer ..." call read_crm '{"account_id":"C-1001"}'
Giá trị bí mật nên truyền qua biến môi trường (--bearer-env, --header-env) thay vì đối số dòng lệnh.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from typing import Any

import httpx2
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


def _parse(result: Any) -> dict:
    text = "\n".join(getattr(c, "text", "") for c in result.content)
    data: Any = getattr(result, "structured_content", None)
    if data is None:
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            data = None
    return {"is_error": bool(result.is_error), "text": text, "data": data}


async def _session(url: str, headers: dict[str, str], timeout: float, fn):
    async with httpx2.AsyncClient(headers=headers, timeout=timeout) as hc:
        async with streamable_http_client(url, http_client=hc) as streams:
            async with ClientSession(streams[0], streams[1]) as s:
                await s.initialize()
                return await fn(s)


async def list_tools(url: str, headers: dict[str, str], timeout: float = 30) -> list[dict]:
    async def go(s: ClientSession):
        r = await s.list_tools()
        return [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in r.tools]
    return await _session(url, headers, timeout, go)


async def call_tool(url: str, headers: dict[str, str], name: str, args: dict, timeout: float = 60) -> dict:
    async def go(s: ClientSession):
        return _parse(await s.call_tool(name, args))
    return await _session(url, headers, timeout, go)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m day28.mcpclient")
    ap.add_argument("--url", required=True)
    ap.add_argument("--bearer-env", help="tên biến môi trường chứa JWT -> Authorization: Bearer")
    ap.add_argument("-H", "--header", action="append", default=[], help="'Tên: giá trị'")
    ap.add_argument("--header-env", action="append", default=[], help="'Tên=TÊN_BIẾN' (giá trị đọc từ biến môi trường)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    c = sub.add_parser("call")
    c.add_argument("tool")
    c.add_argument("args", nargs="?", default="{}")
    a = ap.parse_args(argv)
    headers: dict[str, str] = {}
    if a.bearer_env:
        headers.update(bearer(os.environ[a.bearer_env]))
    for h in a.header:
        k, _, v = h.partition(":")
        headers[k.strip()] = v.strip()
    for h in a.header_env:
        k, _, var = h.partition("=")
        headers[k.strip()] = os.environ[var.strip()]
    try:
        if a.cmd == "list":
            out: Any = asyncio.run(list_tools(a.url, headers))
        else:
            out = asyncio.run(call_tool(a.url, headers, a.tool, json.loads(a.args)))
    except Exception as e:                                        # in lỗi gọn (vd 401 từ middleware), không traceback dài
        msg = str(e)
        for sub_e in getattr(e, "exceptions", []) or []:
            msg = f"{type(sub_e).__name__}: {sub_e}"
        print(json.dumps({"client_error": f"{type(e).__name__}: {msg}"[:500]}, ensure_ascii=False))
        return 2
    print(json.dumps(out, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
