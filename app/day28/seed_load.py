"""Nạp dữ liệu sinh ra vào Postgres (db capstone). Idempotent: chỉ nạp khi crm.accounts rỗng.

    python -m day28.seed_load --dir /tmp/generated

Kết nối bằng biến môi trường libpq (PGHOST, PGUSER, PGPASSWORD, PGDATABASE). Không in mật khẩu.
Đổi seed trên hệ đã có dữ liệu: `make clean && make up` (không TRUNCATE: sự kiện truncate làm khó CDC).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import psycopg

TABLES = [  # thứ tự theo khóa ngoại
    ("crm.accounts", "accounts.csv"),
    ("erp.orders", "orders.csv"),
    ("erp.credit_requests", "credit_requests.csv"),
]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", type=Path, required=True)
    args = ap.parse_args(argv)

    with psycopg.connect(connect_timeout=10) as conn:
        n = conn.execute("SELECT count(*) FROM crm.accounts").fetchone()[0]
        if n > 0:
            print(f"seed_load: crm.accounts đã có {n} dòng -> bỏ qua (idempotent)")
            return 0
        with conn.transaction():
            for table, fname in TABLES:
                path = args.dir / fname
                header = path.read_text(encoding="utf-8").splitlines()[0]
                with conn.cursor().copy(
                    f"COPY {table} ({header}) FROM STDIN WITH (FORMAT csv, HEADER true)"
                ) as cp:
                    cp.write(path.read_bytes())
        for table, _ in TABLES:
            cnt = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            print(f"seed_load: {table} = {cnt}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
