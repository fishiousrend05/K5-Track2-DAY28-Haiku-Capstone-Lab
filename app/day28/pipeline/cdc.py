"""Luồng CDC: bronze -> silver -> contract -> gold -> publish.

Bất biến (giảng viên sẽ thử phá):
- chạy lại cùng lượt -> Bronze không trùng dòng, Gold không đổi;
- vi phạm contract -> Gold GIỮ phiên bản đã công bố; sửa nguồn -> công bố lại;
- xóa dòng nguồn -> biến mất khỏi Silver/Gold/serving;
- người đọc luôn đọc Gold tại manifest.gold_version (không đọc bản mới nhất chưa công bố).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import time

import duckdb
import psycopg
import pyarrow as pa
from confluent_kafka import Consumer, KafkaException, TopicPartition

from ..common.settings import env
from . import contract, lake, lineage, metrics

TOPICS = {"vin.crm.accounts": "C", "vin.erp.orders": "O", "vin.erp.credit_requests": "R"}
OPS = {"c", "u", "d", "r"}
MAX_MESSAGES, MAX_SECONDS = 50_000, 20

BRONZE = "bronze/cdc"
CHECKPOINT = "bronze/_checkpoint/offsets.json"     # offset đã TIÊU THỤ (gồm cả tombstone/quarantine)
SILVER_STATE = "state/silver.json"
MANIFEST = "manifests/latest.json"

BRONZE_SCHEMA = pa.schema([
    ("topic", pa.string()), ("offset_id", pa.int64()), ("key_id", pa.string()), ("op", pa.string()),
    ("after_json", pa.string()), ("source_ms", pa.int64()),
    ("ingested_at", pa.timestamp("us", tz="UTC")), ("run_id", pa.string()),
])

# bảng Silver: topic nguồn + cột có kiểu (biểu thức DuckDB trên after_json)
SILVER = {
    "accounts": ("vin.crm.accounts", {
        "id": "json_extract_string(after_json, '$.id')",
        "display_name": "json_extract_string(after_json, '$.display_name')",
        "region": "json_extract_string(after_json, '$.region')",
        "segment": "json_extract_string(after_json, '$.segment')",
        "status": "json_extract_string(after_json, '$.status')",
        "credit_vnd": "TRY_CAST(json_extract_string(after_json, '$.credit_vnd') AS BIGINT)",
        "updated_at": "TRY_CAST(replace(json_extract_string(after_json, '$.updated_at'), 'Z', '') AS TIMESTAMP)",
    }),
    "orders": ("vin.erp.orders", {
        "id": "json_extract_string(after_json, '$.id')",
        "account_id": "json_extract_string(after_json, '$.account_id')",
        "amount_vnd": "TRY_CAST(json_extract_string(after_json, '$.amount_vnd') AS BIGINT)",
        "status": "json_extract_string(after_json, '$.status')",
        "updated_at": "TRY_CAST(replace(json_extract_string(after_json, '$.updated_at'), 'Z', '') AS TIMESTAMP)",
    }),
    "credit_requests": ("vin.erp.credit_requests", {
        "id": "json_extract_string(after_json, '$.id')",
        "account_id": "json_extract_string(after_json, '$.account_id')",
        "requested_vnd": "TRY_CAST(json_extract_string(after_json, '$.requested_vnd') AS BIGINT)",
        "reason": "json_extract_string(after_json, '$.reason')",
        "status": "json_extract_string(after_json, '$.status')",
        "idempotency_key": "json_extract_string(after_json, '$.idempotency_key')",
        "updated_at": "TRY_CAST(replace(json_extract_string(after_json, '$.updated_at'), 'Z', '') AS TIMESTAMP)",
    }),
}


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _duck() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute("SET threads TO 2")
    return con


def arrow(result) -> pa.Table:
    """Kết quả DuckDB -> pyarrow.Table. DuckDB >= 1.5 trả RecordBatchReader từ .arrow(), bản cũ trả Table."""
    r = result.arrow()
    return r.read_all() if hasattr(r, "read_all") else r


def manifest() -> dict | None:
    return lake.get_json(MANIFEST)


# ------------------------------------------------------------------ bronze
def _validate(topic: str, key: bytes | None, value: bytes | None) -> tuple[dict | None, str | None]:
    """Trả (bản ghi bronze, None) | (None, lý do quarantine) | (None, None) nếu là tombstone."""
    if value is None:
        return None, None                                    # tombstone sau op=d: bỏ qua
    try:
        k = json.loads(key) if key else None
        v = json.loads(value)
    except (ValueError, TypeError):
        return None, "json không hợp lệ"
    key_id = k.get("id") if isinstance(k, dict) else None
    if not isinstance(key_id, str) or not re.fullmatch(rf"{TOPICS[topic]}-[0-9]+", key_id):
        return None, f"khóa sai dạng: {str(key_id)[:40]}"
    op = v.get("op") if isinstance(v, dict) else None
    if op not in OPS:
        return None, f"op không hợp lệ: {op}"
    after = v.get("after")
    if op != "d" and not isinstance(after, dict):
        return None, "thiếu after"
    src = v.get("source") or {}
    return {"key_id": key_id, "op": op, "after_json": json.dumps(after, ensure_ascii=False) if after else None,
            "source_ms": int(src.get("ts_ms") or v.get("ts_ms") or 0)}, None


def step_bronze(run_id: str) -> dict:
    lineage.emit("bronze", "START", run_id, inputs=list(TOPICS))
    existing = lake.read(BRONZE)
    done: dict[str, int] = dict((lake.get_json(CHECKPOINT) or {}).get("offsets", {}))
    if existing is not None and existing.num_rows:
        con = _duck()
        for t, mx in con.execute("SELECT topic, max(offset_id) FROM existing GROUP BY 1").fetchall():
            done[t] = max(done.get(t, -1), mx)

    consumer = Consumer({"bootstrap.servers": env("KAFKA_BOOTSTRAP", "kafka:9092"), "group.id": "day28-bronze",
                         "enable.auto.commit": False, "enable.partition.eof": True})
    rows, quarantined, tombstones = [], [], 0
    consumed = dict(done)
    try:
        assign, high = [], {}
        for topic in TOPICS:
            try:
                low, hi = consumer.get_watermark_offsets(TopicPartition(topic, 0), timeout=10)
            except KafkaException:
                continue                                   # topic chưa tồn tại
            start = max(done.get(topic, -1) + 1, low)
            if start < hi:
                assign.append(TopicPartition(topic, 0, start))
                high[topic] = hi
        if assign:
            consumer.assign(assign)
            remaining, deadline, now = set(high), time.time() + MAX_SECONDS, _now()
            while remaining and time.time() < deadline and len(rows) + len(quarantined) + tombstones < MAX_MESSAGES:
                msg = consumer.poll(1.0)
                if msg is None:
                    continue
                if msg.error():
                    if msg.error().code() == -191:          # _PARTITION_EOF
                        remaining.discard(msg.topic())
                    continue
                topic, off = msg.topic(), msg.offset()
                consumed[topic] = max(consumed.get(topic, -1), off)
                if off >= high[topic] - 1:
                    remaining.discard(topic)
                rec, reason = _validate(topic, msg.key(), msg.value())
                if rec:
                    rows.append({"topic": topic, "offset_id": off, **rec, "ingested_at": now, "run_id": run_id})
                elif reason:
                    quarantined.append({"topic": topic, "offset": off, "reason": reason,
                                        "key": (msg.key() or b"")[:200].decode("utf-8", "replace")})
                else:
                    tombstones += 1
    finally:
        consumer.close()

    if quarantined:
        lake.put_json(f"quarantine/bronze/{_now():%Y%m%d}/{_now():%H%M%S%f}.json",
                      {"run_id": run_id, "records": quarantined})
        metrics.QUARANTINED.labels(stage="bronze").inc(len(quarantined))
    if rows:
        lake.write(BRONZE, pa.Table.from_pylist(rows, schema=BRONZE_SCHEMA), mode="append")
    if consumed != done:                                   # ghi SAU khi append: hỏng giữa chừng không gây trùng
        lake.put_json(CHECKPOINT, {"offsets": consumed, "run_id": run_id, "at": _now()})

    bronze_v = lake.version(BRONZE)
    published = (manifest() or {}).get("bronze_version")
    pending = bronze_v is not None and published != bronze_v   # Bronze mới hơn bản đã công bố (vd. sau contract fail)
    changed = bool(rows) or pending
    lineage.emit("bronze", "COMPLETE", run_id, inputs=list(TOPICS), outputs={BRONZE: len(rows)})
    return {"changed": changed, "rows": len(rows), "quarantined": len(quarantined), "tombstones": tombstones,
            "pending_publish": pending, "bronze_version": bronze_v, "offsets": consumed}


# ------------------------------------------------------------------ silver
def step_silver(run_id: str) -> dict:
    lineage.emit("silver", "START", run_id, inputs=[BRONZE])
    bronze_v = lake.version(BRONZE)
    bronze = lake.read(BRONZE, bronze_v)
    if bronze is None:
        raise RuntimeError("bronze/cdc chưa có dữ liệu")
    con = _duck()
    out = {}
    for name, (topic, cols) in SILVER.items():
        select = ", ".join(f"{expr} AS {col}" for col, expr in cols.items())
        tbl = arrow(con.execute(f"""
            WITH latest AS (
              SELECT *, row_number() OVER (PARTITION BY key_id ORDER BY offset_id DESC) AS rn
              FROM bronze WHERE topic = ?)
            SELECT {select}, offset_id AS _offset, source_ms AS _source_ms
            FROM latest WHERE rn = 1 AND op <> 'd'
            ORDER BY id""", [topic]))
        lake.write(f"silver/{name}", tbl, mode="overwrite")
        out[f"silver/{name}"] = tbl.num_rows
    lake.put_json(SILVER_STATE, {"bronze_version": bronze_v, "run_id": run_id, "at": _now(),
                                 "silver_versions": {k: lake.version(k) for k in out}})
    lineage.emit("silver", "COMPLETE", run_id, inputs=[BRONZE], outputs=out)
    return {"changed": True, "bronze_version": bronze_v, "rows": out}


def _silver_views(con: duckdb.DuckDBPyConnection, names=("accounts", "orders", "credit_requests")) -> None:
    for n in names:
        t = lake.read(f"silver/{n}")
        if t is None:
            raise RuntimeError(f"silver/{n} chưa có")
        con.register(n, t)


# ------------------------------------------------------------------ contract
class ContractViolation(Exception):
    def __init__(self, report: dict):
        super().__init__(f"{len(report['failed'])} kiểm tra không đạt")
        self.report = report


def run_contract(run_id: str, datasets: list[str], step: str, views) -> dict:
    lineage.emit(step, "START", run_id, inputs=[f"silver/{d}" for d in datasets])
    con = _duck()
    views(con)
    report = contract.run(con, contract.load(env("CONTRACTS_DIR", "/contracts"), datasets))
    report.update({"run_id": run_id, "step": step, "at": _now()})
    stamp = f"{_now():%Y%m%d}/{_now():%H%M%S%f}"
    lake.put_json(f"contracts/{stamp}-{step}.json", report)
    lake.put_json(f"contracts/latest-{step}.json", report)
    if report["failed"]:
        for f in report["failed"]:
            metrics.CONTRACT_VIOLATIONS.labels(dataset=f["dataset"], check=f["check"]).inc()
        lake.put_json(f"quarantine/silver/{stamp}-{step}.json",
                      {"run_id": run_id, "step": step, "violations": report["failed"]})
        metrics.QUARANTINED.labels(stage="silver").inc(sum(max(f["violations"], 1) for f in report["failed"]))
        lineage.emit(step, "FAIL", run_id, error=f"vi phạm: {[f['check'] for f in report['failed']]}")
        raise ContractViolation(report)
    lineage.emit(step, "COMPLETE", run_id, outputs={f"contracts/{stamp}-{step}.json": report["checks"]})
    return {"ok": True, "checks": report["checks"]}


def step_contract(run_id: str) -> dict:
    return run_contract(run_id, ["accounts", "orders", "credit_requests"], "contract", _silver_views)


# ------------------------------------------------------------------ gold
def step_gold(run_id: str) -> dict:
    lineage.emit("gold", "START", run_id, inputs=["silver/accounts", "silver/orders", "silver/credit_requests"])
    con = _duck()
    _silver_views(con)
    facts = arrow(con.execute("""
        SELECT a.id AS account_id, a.display_name, a.region, a.segment, a.status, a.credit_vnd,
               CAST(coalesce(o.confirmed_orders, 0) AS INTEGER)   AS confirmed_orders,
               CAST(coalesce(o.confirmed_total_vnd, 0) AS BIGINT) AS confirmed_total_vnd,
               CAST(coalesce(o.paid_orders, 0) AS INTEGER)        AS paid_orders,
               CAST(coalesce(o.total_orders, 0) AS INTEGER)       AS total_orders,
               CAST(coalesce(r.open_requests, 0) AS INTEGER)      AS open_requests,
               o.last_order_at
        FROM accounts a
        LEFT JOIN (
          SELECT account_id,
                 count(*) FILTER (WHERE status IN ('confirmed', 'paid'))            AS confirmed_orders,
                 sum(amount_vnd) FILTER (WHERE status IN ('confirmed', 'paid'))     AS confirmed_total_vnd,
                 count(*) FILTER (WHERE status = 'paid')                            AS paid_orders,
                 count(*)                                                           AS total_orders,
                 max(updated_at)                                                    AS last_order_at
          FROM orders GROUP BY account_id) o ON o.account_id = a.id
        LEFT JOIN (
          SELECT account_id, count(*) FILTER (WHERE status = 'submitted') AS open_requests
          FROM credit_requests GROUP BY account_id) r ON r.account_id = a.id
        ORDER BY a.id"""))
    con.register("facts", facts)
    regions = arrow(con.execute("""
        SELECT region,
               CAST(count(*) AS INTEGER)                 AS accounts,
               CAST(sum(credit_vnd) AS BIGINT)           AS total_credit_vnd,
               CAST(sum(confirmed_orders) AS INTEGER)    AS confirmed_orders,
               CAST(sum(confirmed_total_vnd) AS BIGINT)  AS confirmed_total_vnd,
               CAST(sum(open_requests) AS INTEGER)       AS open_requests
        FROM facts GROUP BY region ORDER BY region"""))
    fv = lake.write("gold/account_facts", facts, mode="overwrite")
    rv = lake.write("gold/region_summary", regions, mode="overwrite")
    lineage.emit("gold", "COMPLETE", run_id, inputs=["silver/accounts", "silver/orders", "silver/credit_requests"],
                 outputs={"gold/account_facts": facts.num_rows, "gold/region_summary": regions.num_rows})
    return {"changed": True, "account_facts_version": fv, "region_summary_version": rv, "rows": facts.num_rows}


# ------------------------------------------------------------------ publish
UPSERT = """
INSERT INTO serving.account_features (account_id, display_name, region, segment, status, credit_vnd,
    confirmed_orders, confirmed_total_vnd, open_requests, gold_version, published_at)
VALUES (%(account_id)s, %(display_name)s, %(region)s, %(segment)s, %(status)s, %(credit_vnd)s,
    %(confirmed_orders)s, %(confirmed_total_vnd)s, %(open_requests)s, %(gold_version)s, %(published_at)s)
ON CONFLICT (account_id) DO UPDATE SET display_name = EXCLUDED.display_name, region = EXCLUDED.region,
    segment = EXCLUDED.segment, status = EXCLUDED.status, credit_vnd = EXCLUDED.credit_vnd,
    confirmed_orders = EXCLUDED.confirmed_orders, confirmed_total_vnd = EXCLUDED.confirmed_total_vnd,
    open_requests = EXCLUDED.open_requests, gold_version = EXCLUDED.gold_version, published_at = EXCLUDED.published_at
"""


def step_publish(run_id: str) -> dict:
    lineage.emit("publish", "START", run_id, inputs=["gold/account_facts", "gold/region_summary"])
    v, rv = lake.version("gold/account_facts"), lake.version("gold/region_summary")
    facts = lake.read("gold/account_facts", v)
    if facts is None:
        raise RuntimeError("gold/account_facts chưa có")
    state = lake.get_json(SILVER_STATE) or {}
    published_at = _now()
    rows = [{**r, "gold_version": v, "published_at": published_at} for r in facts.to_pylist()]
    ids = [r["account_id"] for r in rows]

    with psycopg.connect(host=env("PGHOST", "postgres"), dbname="capstone", user="ingest",
                         password=env("INGEST_DB_PASSWORD"), connect_timeout=10) as conn:
        with conn.transaction(), conn.cursor() as cur:          # MỘT transaction: upsert + xóa khách đã biến mất
            cur.executemany(UPSERT, rows)
            cur.execute("DELETE FROM serving.account_features WHERE NOT (account_id = ANY(%s))", (ids,))
            deleted = cur.rowcount

    # Độ trễ CDC đầu-cuối của LẦN CÔNG BỐ NÀY: chỉ xét sự kiện vào Bronze sau lần công bố trước;
    # lấy sự kiện cũ nhất (trường hợp xấu nhất) = published_at - min(source_ms). Không có sự kiện mới -> None
    # (KHÔNG đo "thời gian từ thay đổi cuối": hệ nhàn rỗi sẽ báo sai).
    prev = manifest() or {}
    con = _duck()
    bronze = lake.read(BRONZE, state.get("bronze_version"))
    cdc_delay = None
    if bronze is not None:
        since = prev.get("published_at")
        q = "SELECT min(source_ms) FROM bronze WHERE source_ms > 0"
        args: list = []
        if since:
            q += " AND ingested_at > CAST(? AS TIMESTAMPTZ)"
            args.append(str(since))
        min_src = con.execute(q, args).fetchone()[0]
        if min_src:
            cdc_delay = round(published_at.timestamp() - min_src / 1000, 3)

    m = {"gold_version": v, "region_summary_version": rv, "bronze_version": state.get("bronze_version"),
         "silver_versions": state.get("silver_versions"), "rows": len(rows), "deleted_from_serving": deleted,
         "published_at": published_at, "cdc_delay_seconds": cdc_delay, "run_id": run_id}
    lake.put_json(f"manifests/history/v{v:06d}.json", m)
    lake.put_json(MANIFEST, m)
    metrics.GOLD_VERSION.set(v)
    metrics.PUBLISHED.set(published_at.timestamp())
    if cdc_delay is not None:
        metrics.CDC_DELAY.set(cdc_delay)
    lineage.emit("publish", "COMPLETE", run_id, inputs=["gold/account_facts"],
                 outputs={"serving.account_features": len(rows), MANIFEST: 1})
    return {"changed": prev.get("gold_version") != v, "gold_version": v, "rows": len(rows),
            "deleted": deleted, "cdc_delay_seconds": cdc_delay}
