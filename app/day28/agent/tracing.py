"""Trace Langfuse cho agent-api (CP6, docs/CP6-DESIGN.md I1, I10, I12, I13).

Tùy chọn hoàn toàn: thiếu LANGFUSE_PUBLIC_KEY/SECRET_KEY hoặc Langfuse không chạy thì mọi hàm ở đây thành no-op,
và lỗi của Langfuse KHÔNG BAO GIỜ làm hỏng lượt chat (SDK gửi nền qua OTLP, có timeout).

Mỗi /chat, /chat/resume = một trace "agent-chat" (sessionId = <sub>:<thread>, userId = sub, tags [role, kind]).
Span công cụ và generation LLM do langfuse.langchain.CallbackHandler tạo. Header W3C `traceparent` của span hiện tại
được gửi sang LiteLLM (LLM và /mcp) để span phía gateway nằm chung trace (điểm cộng "nối trace bằng traceparent").
"""
from __future__ import annotations

import logging
import os
import re
from contextlib import ExitStack, contextmanager
from typing import Any, Iterator

log = logging.getLogger("day28.agent.tracing")

# Lớp che thứ hai (lớp một: JWT không bao giờ là input của tool): mọi chuỗi giống JWT/khóa đều bị thay trước khi gửi
_JWT = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")
_KEY = re.compile(r"\b(?:sk|pk)-(?:lf-)?[A-Za-z0-9_-]{16,}")


def _mask_value(v: Any) -> Any:
    if isinstance(v, str):
        return _KEY.sub("***", _JWT.sub("***JWT***", v))
    if isinstance(v, dict):
        return {k: _mask_value(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_mask_value(x) for x in v]
    return v


def _mask(*, data: Any, **_: Any) -> Any:
    return _mask_value(data)


_client: Any = None          # None = chưa khởi tạo; False = tắt


def client():
    global _client
    if _client is None:
        pk, sk = os.environ.get("LANGFUSE_PUBLIC_KEY"), os.environ.get("LANGFUSE_SECRET_KEY")
        if not pk or not sk:
            log.info("Langfuse: thiếu key, tắt trace")
            _client = False
        else:
            try:
                from langfuse import Langfuse
                _client = Langfuse(public_key=pk, secret_key=sk,
                                   base_url=os.environ.get("LANGFUSE_HOST", "http://langfuse-web:3000"),
                                   # timeout 15 s: gửi ở luồng nền nên không làm chậm chat; 5 s làm rơi lô span khi
                                   # langfuse-web bận (tổng duyệt máy trống: 1/42 thread mất trace dưới tải)
                                   timeout=15, flush_interval=2, mask=_mask, environment="day28")
                log.info("Langfuse: bật trace -> %s", os.environ.get("LANGFUSE_HOST"))
            except Exception as e:                               # SDK lỗi -> tắt trace, agent vẫn chạy
                log.warning("Langfuse: không khởi tạo được (%s), tắt trace", type(e).__name__)
                _client = False
    return _client or None


def shutdown() -> None:
    lf = client()
    if lf:
        try:
            lf.shutdown()
        except Exception:
            pass


def propagation_headers() -> dict[str, str]:
    """`traceparent` (W3C) của span đang chạy; rỗng nếu không có trace."""
    if not client():
        return {}
    try:
        from opentelemetry.propagate import inject
        carrier: dict[str, str] = {}
        inject(carrier)
        return {k: v for k, v in carrier.items() if k in ("traceparent", "tracestate")}
    except Exception:
        return {}


class Trace:
    def __init__(self, span: Any = None, lf: Any = None):
        self._span, self._lf = span, lf
        self.callbacks: list = []
        self.trace_id: str | None = None
        if span is not None:
            try:
                from langfuse.langchain import CallbackHandler
                self.callbacks = [CallbackHandler()]
                self.trace_id = lf.get_current_trace_id()
            except Exception as e:
                log.warning("Langfuse: không tạo được CallbackHandler (%s)", type(e).__name__)

    def headers(self) -> dict[str, str]:
        return propagation_headers() if self._span is not None else {}

    def end(self, output: dict) -> None:
        if self._span is None:
            return
        try:
            self._span.update(output=output, level="WARNING" if output.get("status") == "error" else None)
            self._lf.set_current_trace_io(output=output)
        except Exception as e:
            log.debug("Langfuse: update lỗi %s", e)


NOOP = Trace()


@contextmanager
def chat_trace(*, sub: str, role: str, thread_key: str, message: str, kind: str) -> Iterator[Trace]:
    lf = client()
    stack = ExitStack()
    t = NOOP
    if lf:
        try:
            from langfuse import propagate_attributes
            span = stack.enter_context(lf.start_as_current_observation(
                name="agent-chat", as_type="agent", input={"message": message, "kind": kind}))
            stack.enter_context(propagate_attributes(trace_name="agent-chat", session_id=thread_key, user_id=sub,
                                                     tags=[role, kind], metadata={"role": role}))
            lf.set_current_trace_io(input={"message": message, "kind": kind})
            t = Trace(span, lf)
        except Exception as e:
            log.warning("Langfuse: không mở được trace (%s), chạy tiếp không trace", type(e).__name__)
            stack.close()
            stack, t = ExitStack(), NOOP
    with stack:                     # lỗi trong thân lượt chat đi qua span (đánh dấu lỗi) rồi lan ra như bình thường
        yield t
