"""Xác thực bearer token tĩnh (so sánh hằng thời gian) cho API nội bộ."""
from __future__ import annotations

import hmac

from fastapi import Header, HTTPException


def bearer_dependency(expected: str):
    """Tạo dependency FastAPI kiểm `Authorization: Bearer <expected>`."""
    want = expected.encode()

    def check(authorization: str | None = Header(default=None)) -> None:
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="thiếu bearer token")
        got = authorization[len("Bearer "):].strip().encode()
        if not hmac.compare_digest(got, want):
            raise HTTPException(status_code=401, detail="token không hợp lệ")

    return check
