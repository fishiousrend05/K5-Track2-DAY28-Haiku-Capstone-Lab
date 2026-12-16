"""Luồng tài liệu: docs_bronze -> docs_silver -> docs_contract -> docs_embed (Qdrant)."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

import duckdb
import pyarrow as pa

from .. import knowledge
from ..common.settings import env
from . import lake, lineage, metrics
from .cdc import _duck, arrow, run_contract

BRONZE = "bronze/documents"
SILVER = "silver/documents"
FIELDS = ("id", "title", "category", "min_role", "content")
SCHEMA = pa.schema([("seq", pa.int64()), ("doc_id", pa.string()), ("revision", pa.string()), ("op", pa.string()),
                    ("doc_json", pa.string()), ("source_file", pa.string()),
                    ("ingested_at", pa.timestamp("us", tz="UTC")), ("run_id", pa.string())])


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _latest(con: duckdb.DuckDBPyConnection) -> dict[str, tuple[str, str]]:
    """doc_id -> (revision, op) của bản ghi mới nhất trong Bronze."""
    b = lake.read(BRONZE)
    if b is None:
        return {}
    con.register("b", b)
    return {d: (r, o) for d, r, o in con.execute(
        "SELECT doc_id, revision, op FROM (SELECT *, row_number() OVER (PARTITION BY doc_id ORDER BY seq DESC) rn FROM b) WHERE rn = 1"
    ).fetchall()}


def step_docs_bronze(run_id: str) -> dict:
    lineage.emit("docs_bronze", "START", run_id, inputs=["file:///docs"])
    con = _duck()
    latest = _latest(con)
    b = lake.read(BRONZE)
    seq = (con.execute("SELECT max(seq) FROM b").fetchone()[0] or 0) if b is not None and b.num_rows else 0
    rows, bad, seen, now = [], [], set(), _now()
    for f in sorted(Path(env("DOCS_DIR", "/docs")).glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            doc_id = d["id"]
            if not isinstance(doc_id, str):
                raise ValueError("id không phải chuỗi")
        except (ValueError, KeyError, TypeError) as e:
            bad.append({"file": f.name, "reason": str(e)[:200]})
            continue
        canon = json.dumps({k: d.get(k) for k in FIELDS}, ensure_ascii=False, sort_keys=True)
        rev = hashlib.sha256(canon.encode("utf-8")).hexdigest()
        seen.add(doc_id)
        if latest.get(doc_id) != (rev, "u"):
            seq += 1
            rows.append({"seq": seq, "doc_id": doc_id, "revision": rev, "op": "u", "doc_json": canon,
                         "source_file": f.name, "ingested_at": now, "run_id": run_id})
    for doc_id, (rev, op) in latest.items():                # tài liệu biến mất -> ghi xóa
        if op == "u" and doc_id not in seen:
            seq += 1
            rows.append({"seq": seq, "doc_id": doc_id, "revision": rev, "op": "d", "doc_json": None,
                         "source_file": None, "ingested_at": now, "run_id": run_id})
    if bad:
        lake.put_json(f"quarantine/docs/{now:%Y%m%d}/{now:%H%M%S%f}.json", {"run_id": run_id, "files": bad})
        metrics.QUARANTINED.labels(stage="docs").inc(len(bad))
    if rows:
        lake.write(BRONZE, pa.Table.from_pylist(rows, schema=SCHEMA), mode="append")
    with knowledge._qdrant() as q:
        indexed = knowledge.indexed_docs(q)
    expected = len(seen)
    reindex = indexed != expected                            # Qdrant mất dữ liệu / lệch -> dựng lại
    lineage.emit("docs_bronze", "COMPLETE", run_id, inputs=["file:///docs"], outputs={BRONZE: len(rows)})
    return {"changed": bool(rows) or reindex, "rows": len(rows), "files": len(seen), "quarantined": len(bad),
            "qdrant_documents": indexed, "reindex": reindex}


def step_docs_silver(run_id: str) -> dict:
    lineage.emit("docs_silver", "START", run_id, inputs=[BRONZE])
    b = lake.read(BRONZE)
    if b is None:
        raise RuntimeError("bronze/documents chưa có")
    con = _duck()
    tbl = arrow(con.execute("""
        WITH l AS (SELECT *, row_number() OVER (PARTITION BY doc_id ORDER BY seq DESC) rn FROM b)
        SELECT doc_id,
               json_extract_string(doc_json, '$.title')    AS title,
               json_extract_string(doc_json, '$.category') AS category,
               json_extract_string(doc_json, '$.min_role') AS min_role,
               json_extract_string(doc_json, '$.content')  AS content,
               revision
        FROM l WHERE rn = 1 AND op <> 'd' ORDER BY doc_id"""))
    lake.write(SILVER, tbl, mode="overwrite")
    lineage.emit("docs_silver", "COMPLETE", run_id, inputs=[BRONZE], outputs={SILVER: tbl.num_rows})
    return {"changed": True, "rows": tbl.num_rows}


def _doc_views(con: duckdb.DuckDBPyConnection) -> None:
    t = lake.read(SILVER)
    if t is None:
        raise RuntimeError("silver/documents chưa có")
    con.register("documents", t)


def step_docs_contract(run_id: str) -> dict:
    return run_contract(run_id, ["documents"], "docs_contract", _doc_views)


def step_docs_embed(run_id: str) -> dict:
    lineage.emit("docs_embed", "START", run_id, inputs=[SILVER])
    docs = lake.read(SILVER).to_pylist()
    res = knowledge.index_documents(docs)
    metrics.DOCS_INDEXED.set(res["indexed_documents"])
    lineage.emit("docs_embed", "COMPLETE", run_id, inputs=[SILVER], outputs={"qdrant://docs": res["chunks"]})
    return {"changed": True, **res}
