"""Đọc cấu hình từ biến môi trường. Không bao giờ in giá trị bí mật."""
from __future__ import annotations

import os


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None or value == "":
        raise RuntimeError(f"thiếu biến môi trường {name}")
    return value
