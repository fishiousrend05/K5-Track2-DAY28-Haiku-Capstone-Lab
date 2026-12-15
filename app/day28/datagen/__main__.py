"""Bộ sinh dữ liệu CRM/ERP xác định.

    python -m day28.datagen --seed 42 --out /data/generated

Cùng seed -> cùng bytes: chỉ dùng random.Random(seed), mốc thời gian cố định, sắp theo id,
CSV UTF-8 xuống dòng LF. Không dùng now(), uuid4(), hash() hay thứ tự của set.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import random
import sys
from pathlib import Path

from .names import DOMAINS, NAMES, PREFIXES, REASONS, REGIONS

BASE = dt.datetime(2026, 11, 30, 17, 0, 0, tzinfo=dt.timezone.utc)   # mốc cố định, không dùng now()
M = 1_000_000

N_ACCOUNTS, N_ORDERS, N_REQUESTS = 200, 2000, 300
CAPS = {"sme": 400 * M, "mid": 2_000 * M, "enterprise": 10_000 * M}   # trần hạn mức theo phân khúc
SEGMENTS = [("sme", 0.60), ("mid", 0.30), ("enterprise", 0.10)]
STATUSES = [("active", 0.80), ("paused", 0.10), ("pending", 0.10)]
CREDIT_M = {"sme": (50, 400), "mid": (300, 2_000), "enterprise": (1_000, 10_000)}   # triệu VND
ORDER_M = {"sme": (1, 80), "mid": (5, 300), "enterprise": (20, 1_500)}
ORDER_WEIGHT = {"sme": 1, "mid": 3, "enterprise": 5}
ORDER_STATUS = [("draft", 0.15), ("confirmed", 0.45), ("paid", 0.40)]
REQ_STATUS = [("submitted", 0.30), ("approved", 0.45), ("rejected", 0.25)]
MAX_REQUEST = 5_000 * M


def pick(rng: random.Random, table: list[tuple[str, float]]) -> str:
    """Chọn theo xác suất bằng một lần rng.random() (ổn định, không phụ thuộc thư viện)."""
    x, acc = rng.random(), 0.0
    for value, p in table:
        acc += p
        if x < acc:
            return value
    return table[-1][0]


def ts(rng: random.Random, max_days: int) -> str:
    t = BASE - dt.timedelta(minutes=rng.randint(0, max_days * 24 * 60))
    return t.isoformat()


def gen_accounts(rng: random.Random) -> list[dict]:
    combos = sorted(f"{p} {n} {d}" for p in PREFIXES for n in NAMES for d in DOMAINS)
    rng.shuffle(combos)
    rows = []
    for i in range(N_ACCOUNTS):
        seg = pick(rng, SEGMENTS)
        lo, hi = CREDIT_M[seg]
        rows.append({
            "id": f"C-{1001 + i}",
            "display_name": combos[i],
            "region": REGIONS[rng.randrange(len(REGIONS))] if i >= len(REGIONS) else REGIONS[i],  # đủ 8 vùng
            "segment": seg,
            "status": pick(rng, STATUSES),
            "credit_vnd": rng.randint(lo, hi) * M,
            "updated_at": ts(rng, 365),
        })
    return rows


def gen_orders(rng: random.Random, accounts: list[dict]) -> list[dict]:
    weights = [ORDER_WEIGHT[a["segment"]] for a in accounts]
    total = sum(weights)
    rows = []
    for i in range(N_ORDERS):
        x, acc, acct = rng.random() * total, 0, accounts[-1]
        for a, w in zip(accounts, weights):
            acc += w
            if x < acc:
                acct = a
                break
        lo, hi = ORDER_M[acct["segment"]]
        rows.append({
            "id": f"O-{100001 + i}",
            "account_id": acct["id"],
            "amount_vnd": rng.randint(lo, hi) * M,
            "status": pick(rng, ORDER_STATUS),
            "updated_at": ts(rng, 180),
        })
    return rows


def gen_requests(rng: random.Random, accounts: list[dict], seed: int) -> list[dict]:
    rows = []
    for i in range(N_REQUESTS):
        acct = accounts[rng.randrange(len(accounts))]
        top = min(MAX_REQUEST, CAPS[acct["segment"]]) // M
        created = BASE - dt.timedelta(minutes=rng.randint(0, 180 * 24 * 60))
        rows.append({
            "id": f"R-{500001 + i}",                       # dải 6 chữ số; mcp-actions dùng dải >= 10 chữ số
            "account_id": acct["id"],
            "requested_vnd": rng.randint(1, top) * M,
            "reason": REASONS[rng.randrange(len(REASONS))],
            "status": pick(rng, REQ_STATUS),
            "idempotency_key": f"seed-{seed}-{i + 1:04d}",
            "created_at": created.isoformat(),
            "updated_at": (created + dt.timedelta(minutes=rng.randint(0, 7 * 24 * 60))).isoformat(),
        })
    return rows


def check(accounts: list[dict], orders: list[dict], requests: list[dict]) -> None:
    """Bất biến của dữ liệu sinh ra (sai là lỗi của bộ sinh, không phải của pipeline)."""
    ids = {a["id"] for a in accounts}
    assert len(ids) == N_ACCOUNTS and len({a["display_name"] for a in accounts}) == N_ACCOUNTS
    assert len({a["region"] for a in accounts}) == len(REGIONS)
    assert all(0 <= a["credit_vnd"] <= CAPS[a["segment"]] for a in accounts)
    assert all(o["account_id"] in ids and o["amount_vnd"] % M == 0 for o in orders)
    assert all(r["account_id"] in ids and 0 < r["requested_vnd"] <= MAX_REQUEST for r in requests)


def to_csv(rows: list[dict]) -> bytes:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()), lineterminator="\n")
    w.writeheader()
    for r in sorted(rows, key=lambda r: (len(r["id"]), r["id"])):
        w.writerow(r)
    return buf.getvalue().encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args(argv)

    rng = random.Random(args.seed)
    accounts = gen_accounts(rng)
    orders = gen_orders(rng, accounts)
    requests = gen_requests(rng, accounts, args.seed)
    check(accounts, orders, requests)

    args.out.mkdir(parents=True, exist_ok=True)
    sums = []
    for name, rows in (("accounts.csv", accounts), ("orders.csv", orders), ("credit_requests.csv", requests)):
        data = to_csv(rows)
        (args.out / name).write_bytes(data)
        sums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    manifest = "".join(sums).encode()
    (args.out / "SHA256SUMS").write_bytes(manifest)
    digest = hashlib.sha256(manifest).hexdigest()
    if not args.quiet:
        print(f"datagen seed={args.seed} accounts={len(accounts)} orders={len(orders)} "
              f"credit_requests={len(requests)} checksum={digest}")
    else:
        print(digest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
