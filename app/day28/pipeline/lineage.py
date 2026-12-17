"""Sự kiện lineage theo OpenLineage RunEvent (START / COMPLETE / FAIL), lưu ở lake/lineage/YYYYMMDD/."""
from __future__ import annotations

import datetime as dt
import uuid

from . import lake

PRODUCER = "https://github.com/fishiousrend05/K5-Track2-DAY28-Haiku-Capstone-Lab/pipeline"
SCHEMA = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"
NAMESPACE = "vin-day28"
_NS = uuid.uuid5(uuid.NAMESPACE_URL, PRODUCER)


def run_uuid(run_id: str, step: str) -> str:
    """Cùng airflow_run_id + bước -> cùng runId (chạy lại vẫn truy vết được)."""
    return str(uuid.uuid5(_NS, f"{run_id}:{step}"))


def _where(name: str) -> tuple[str, str]:
    """Tên ngắn trong code -> (namespace, name) theo quy ước dataset naming của OpenLineage."""
    if name.startswith("vin."):
        return "kafka://kafka:9092", name
    if name.startswith("serving."):
        return "postgres://postgres:5432", f"capstone.{name}"
    if name.startswith("file://"):
        return "file", name[len("file://"):]
    if name.startswith("qdrant://"):
        return "qdrant://qdrant:6333", name[len("qdrant://"):]
    return "s3://lake", name


def _ds(name: str, rows: int | None = None) -> dict:
    ns, nm = _where(name)
    d: dict = {"namespace": ns, "name": nm, "facets": {}}
    if rows is not None:
        d["facets"]["outputStatistics"] = {"_producer": PRODUCER, "_schemaURL": SCHEMA, "rowCount": int(rows)}
    return d


def emit(step: str, state: str, run_id: str, inputs: list[str] | None = None,
         outputs: dict[str, int] | None = None, error: str | None = None) -> dict:
    now = dt.datetime.now(dt.timezone.utc)
    run: dict = {"runId": run_uuid(run_id, step), "facets": {"airflow": {"_producer": PRODUCER, "airflow_run_id": run_id}}}
    if error:
        run["facets"]["errorMessage"] = {"_producer": PRODUCER, "message": error[:2000], "programmingLanguage": "python"}
    event = {
        "eventType": state,
        "eventTime": now.isoformat(),
        "producer": PRODUCER,
        "schemaURL": SCHEMA,
        "run": run,
        "job": {"namespace": NAMESPACE, "name": step},
        "inputs": [_ds(n) for n in (inputs or [])],
        "outputs": [_ds(n, r) for n, r in (outputs or {}).items()],
    }
    key = f"lineage/{now:%Y%m%d}/{now:%H%M%S%f}-{step}-{state}.json"
    lake.put_json(key, event)
    return event


def recent(limit: int = 20) -> list[dict]:
    """Sự kiện mới nhất (chỉ quét 2 ngày gần nhất để danh sách không phình)."""
    today = dt.datetime.now(dt.timezone.utc)
    keys: list[str] = []
    for d in (today, today - dt.timedelta(days=1)):
        keys += lake.list_keys(f"lineage/{d:%Y%m%d}/")
    keys = sorted(keys, reverse=True)[: max(1, min(limit, 500))]
    return [e for e in (lake.get_json(k) for k in keys) if e]
