"""Xác thực bearer token tĩnh (so sánh hằng thời gian) cho API nội bộ."""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException


def token_matches(got: str, *expected: str) -> bool:
    """So sánh hằng thời gian với TỪNG token hợp lệ (không dừng sớm ở token đầu khớp)."""
    g = got.encode()
    ok = False
    for e in expected:
        ok |= hmac.compare_digest(g, e.encode())
    return ok


def bearer_dependency(*expected: str):
    """Dependency FastAPI kiểm `Authorization: Bearer <một trong các token expected>`."""

    def check(authorization: str | None = Header(default=None)) -> None:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="thiếu bearer token")
        if not token_matches(authorization[len("Bearer "):].strip(), *expected):
            raise HTTPException(status_code=401, detail="token không hợp lệ")

    return check
