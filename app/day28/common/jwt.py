"""JWT dùng chung (HS256, iss=vin-day28). Backend và TỪNG MCP server tự verify, không tin lẫn nhau.

Ký token cho kiểm thử (chạy TRONG container có JWT_SECRET, chỉ in token ra stdout):
    python -m day28.common.jwt issue --sub demo --role analyst --ttl 300
"""
from __future__ import annotations

import argparse
import sys
import time

import jwt as pyjwt

from .settings import env

ISSUER = "vin-day28"
ALGORITHM = "HS256"                       # cố định: không bao giờ nhận "none" hay thuật toán khóa công khai
ROLES = frozenset({"viewer", "analyst", "admin", "research"})
LEEWAY = 10                               # giây lệch đồng hồ cho phép


class AuthError(Exception):
    """status 401: không biết là ai (thiếu/sai/hết hạn). status 403: biết là ai nhưng vai trò không hợp lệ."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def issue(sub: str, role: str, ttl: int, secret: str | None = None) -> str:
    now = int(time.time())
    return pyjwt.encode({"iss": ISSUER, "sub": sub, "role": role, "iat": now, "exp": now + int(ttl)},
                        secret or env("JWT_SECRET"), algorithm=ALGORITHM)


def verify(token: str, secret: str | None = None) -> dict:
    try:
        claims = pyjwt.decode(token, secret or env("JWT_SECRET"), algorithms=[ALGORITHM], issuer=ISSUER,
                              leeway=LEEWAY, options={"require": ["exp", "iat", "iss", "sub", "role"]})
    except pyjwt.ExpiredSignatureError:
        raise AuthError(401, "token hết hạn") from None
    except pyjwt.MissingRequiredClaimError as e:
        raise AuthError(401, f"token thiếu claim {e.claim}") from None
    except pyjwt.InvalidTokenError as e:              # sai chữ ký, sai iss, alg lạ/none, sai định dạng
        raise AuthError(401, f"token không hợp lệ ({type(e).__name__})") from None
    if not isinstance(claims.get("sub"), str) or not claims["sub"]:
        raise AuthError(401, "token thiếu sub")
    if claims.get("role") not in ROLES:
        raise AuthError(403, "vai trò không hợp lệ")
    return claims


def from_header(value: str | None) -> dict:
    """Header `Authorization: Bearer <jwt>` -> claims."""
    if not value or not value.startswith("Bearer ") or not value[7:].strip():
        raise AuthError(401, "thiếu bearer token")
    return verify(value[7:].strip())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m day28.common.jwt")
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("issue", help="ký token (ttl âm = token đã hết hạn, để kiểm thử)")
    i.add_argument("--sub", required=True)
    i.add_argument("--role", required=True, help="không kiểm ở đây để bộ kiểm tạo được token vai trò lạ")
    i.add_argument("--ttl", type=int, default=300)
    a = ap.parse_args(argv)
    print(issue(a.sub, a.role, a.ttl))
    return 0


if __name__ == "__main__":
    sys.exit(main())
