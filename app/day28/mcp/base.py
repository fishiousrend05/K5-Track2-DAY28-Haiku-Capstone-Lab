"""Nền chung cho 3 MCP server (SDK `mcp` 2.x, streamable HTTP tại /mcp, stateless, phản hồi JSON).

Hai chốt xác thực, cả hai đều đọc JWT từ header của REQUEST (không bao giờ từ tham số công cụ):
  1. middleware ASGI bọc /mcp: thiếu/sai/hết hạn token -> HTTP 401, vai trò lạ -> 403, trước khi vào giao thức MCP;
  2. `async with srv.call(ctx, "<tool>") as claims:` ở dòng đầu mỗi công cụ: verify lại + tra ma trận quyền
     (roles.TOOL_ROLES). Bị từ chối -> ToolError "403 forbidden: ..." (MCP trả isError=true).
"""
from __future__ import annotations

import json
import logging
import time
from contextlib import asynccontextmanager
from typing import AsyncIterator

import uvicorn
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from ..common import jwt
from ..common.roles import allowed

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
for noisy in ("mcp", "httpx", "httpx2", "uvicorn.access"):
    logging.getLogger(noisy).setLevel(logging.WARNING)

CALLS = Counter("day28_mcp_tool_calls_total", "Số lời gọi công cụ MCP", ["server", "tool", "outcome"])
SECONDS = Histogram("day28_mcp_tool_seconds", "Thời gian chạy công cụ MCP", ["server", "tool"],
                    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30))
DENIED = Counter("day28_mcp_tool_denied_total", "Lời gọi công cụ bị từ chối theo ma trận quyền", ["server", "tool", "role"])
AUTH_FAIL = Counter("day28_mcp_auth_failures_total", "Request /mcp bị chặn ở middleware", ["server", "reason"])


class Invalid(ToolError):
    """Tham số sai: thông điệp rõ để mô hình tự sửa."""


class McpApp:
    def __init__(self, name: str, instructions: str):
        self.name = name
        self.log = logging.getLogger(f"day28.{name}")
        self.mcp = MCPServer(name, instructions=instructions, version="1.0")
        self.mcp.custom_route("/health", methods=["GET"])(self._health)
        self.mcp.custom_route("/metrics", methods=["GET"])(self._metrics)

    async def _health(self, request: Request) -> Response:
        return JSONResponse({"status": "ok", "server": self.name})

    async def _metrics(self, request: Request) -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    # ------------------------------------------------------------------ chốt 2: trong từng công cụ
    @asynccontextmanager
    async def call(self, ctx: Context, tool: str) -> AsyncIterator[dict]:
        headers = ctx.headers or {}
        try:
            claims = jwt.from_header(headers.get("authorization"))
        except jwt.AuthError as e:
            CALLS.labels(self.name, tool, "denied").inc()
            raise ToolError(f"{e.status} {'unauthorized' if e.status == 401 else 'forbidden'}: {e}") from None
        role = claims["role"]
        if not allowed(tool, role):
            CALLS.labels(self.name, tool, "denied").inc()
            DENIED.labels(self.name, tool, role).inc()
            self.log.info("từ chối tool=%s sub=%s role=%s", tool, claims["sub"], role)
            raise ToolError(f"403 forbidden: vai trò {role} không được dùng {tool}")
        t0 = time.perf_counter()
        try:
            yield claims
        except Invalid:
            CALLS.labels(self.name, tool, "invalid").inc()
            raise
        except ToolError:
            CALLS.labels(self.name, tool, "error").inc()
            raise
        except Exception as e:                       # lỗi không lường trước: log đủ, trả mô hình thông điệp ngắn
            CALLS.labels(self.name, tool, "error").inc()
            self.log.exception("tool=%s sub=%s lỗi", tool, claims["sub"])
            raise ToolError(f"lỗi nội bộ khi chạy {tool} ({type(e).__name__})") from None
        else:
            CALLS.labels(self.name, tool, "ok").inc()
        finally:
            SECONDS.labels(self.name, tool).observe(time.perf_counter() - t0)

    # ------------------------------------------------------------------ chốt 1: middleware HTTP
    def asgi(self):
        inner = self.mcp.streamable_http_app(
            stateless_http=True, json_response=True,
            # chỉ nghe trong mạng compose + cổng host bind 127.0.0.1; Host header là tên service nên tắt kiểm DNS rebinding
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
        server = self.name

        async def app(scope, receive, send):
            if scope["type"] == "http" and scope["path"].rstrip("/") == "/mcp":
                hdr = dict(scope.get("headers") or [])
                raw = hdr.get(b"authorization", b"").decode("latin-1")
                try:
                    jwt.from_header(raw)
                except jwt.AuthError as e:
                    AUTH_FAIL.labels(server, "forbidden" if e.status == 403 else "unauthorized").inc()
                    body = json.dumps({"error": str(e)}, ensure_ascii=False).encode()
                    await send({"type": "http.response.start", "status": e.status,
                                "headers": [(b"content-type", b"application/json"),
                                            (b"www-authenticate", b'Bearer realm="vin-day28"')]})
                    await send({"type": "http.response.body", "body": body})
                    return
            await inner(scope, receive, send)

        return app

    def run(self, port: int = 8000) -> None:
        uvicorn.run(self.asgi(), host="0.0.0.0", port=port, log_level="warning", lifespan="on")


def bounded(name: str, value: int, lo: int, hi: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not lo <= value <= hi:
        raise Invalid(f"{name} phải là số nguyên trong [{lo}, {hi}]")
    return value


def one_of(name: str, value: str | None, choices: tuple[str, ...]) -> str | None:
    if value is not None and value not in choices:
        raise Invalid(f"{name} phải là một trong {list(choices)}")
    return value
