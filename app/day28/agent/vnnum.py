"""Đọc số tiền/số lượng tiếng Việt trong văn bản: "500 triệu", "1,2 tỷ", "500.000.000 VND", "2 tỷ 500 triệu", "45tr".

Dùng chung cho cổng ý định của agent (tham số phải khớp tin nhắn người dùng) và cho bộ test chấp nhận
(so số trong câu trả lời với sự thật). Không đụng tới mã định danh như C-1001, R-…, O-…, DOC-X-01.
"""
from __future__ import annotations

import re

_UNITS = {"tỷ": 10**9, "tỉ": 10**9, "ty": 10**9, "triệu": 10**6, "trieu": 10**6, "tr": 10**6,
          "nghìn": 10**3, "ngàn": 10**3, "nghin": 10**3, "ngan": 10**3, "k": 10**3}
# số đứng sau chữ/dấu gạch nối (C-1001, DOC-CREDIT-01, R-123) không phải số tiền
_NUM = re.compile(
    r"(?<![\w-])(\d{1,3}(?:[.,\s]\d{3})+(?![\d])|\d+(?:[.,]\d+)?)\s*(tỷ|tỉ|ty|triệu|trieu|tr|nghìn|ngàn|nghin|ngan|k)?(?!\w)",
    re.IGNORECASE)
_GROUPED = re.compile(r"^\d{1,3}(?:[.,\s]\d{3})+$")


def _value(num: str, unit: str | None) -> int | None:
    mult = _UNITS.get((unit or "").lower(), 1)
    if _GROUPED.match(num):
        base = float(re.sub(r"[.,\s]", "", num))                 # 500.000.000 / 1.200 triệu -> phân tách nghìn
    else:
        base = float(num.replace(",", "."))                      # 1,2 tỷ / 1.5 triệu -> thập phân
    v = base * mult
    return int(round(v)) if v == v else None


def numbers(text: str) -> list[int]:
    """Mọi số đọc được, kèm tổng của cụm liền nhau kiểu '2 tỷ 500 triệu'."""
    out: list[int] = []
    prev: tuple[int, int, int] | None = None                   # (giá trị, hệ số đơn vị, vị trí kết thúc)
    for m in _NUM.finditer(text or ""):
        v = _value(m.group(1), m.group(2))
        if v is None:
            continue
        out.append(v)
        mult = _UNITS.get((m.group(2) or "").lower(), 1)
        if prev and mult > 1 and prev[1] > mult and text[prev[2]:m.start()].strip() in ("", ","):
            out.append(prev[0] + v)                              # 2 tỷ 500 triệu = 2.500.000.000
        prev = (v, mult, m.end()) if mult > 1 else None
    return out


def contains(text: str, value: int) -> bool:
    return int(value) in numbers(text)
