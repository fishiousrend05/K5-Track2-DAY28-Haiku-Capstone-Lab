"""API pipeline (cổng 8000 trong container, 28116 trên host).

Bearer PIPELINE_TOKEN: mọi đường (Airflow chạy bước). Bearer PIPELINE_READ_TOKEN: chỉ các đường GET đọc dữ liệu
đã công bố (mcp-data dùng: không chạy được POST /steps). /health, /metrics không cần token.

    uvicorn day28.pipeline.api:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import logging
import threading
import traceback

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from pydantic import BaseModel, Field

from ..common.auth import bearer_dependency
from ..common.settings import env
from . import cdc, docs, lake, lineage, metrics

log = logging.getLogger("day28.pipeline")
app = FastAPI(title="vin-day28 pipeline", version="1.0")
auth = Depends(bearer_dependency(env("PIPELINE_TOKEN")))
read_auth = Depends(bearer_dependency(env("PIPELINE_TOKEN"), env("PIPELINE_READ_TOKEN")))

# Hai khóa: luồng CDC và luồng tài liệu ghi vào các bảng khác nhau nên chạy song song được.
LOCKS = {"cdc": threading.Lock(), "docs": threading.Lock()}
STEPS = {
    "bronze": ("cdc", cdc.step_bronze), "silver": ("cdc", cdc.step_silver),
    "contract": ("cdc", cdc.step_contract), "gold": ("cdc", cdc.step_gold), "publish": ("cdc", cdc.step_publish),
    "docs_bronze": ("docs", docs.step_docs_bronze), "docs_silver": ("docs", docs.step_docs_silver),
    "docs_contract": ("docs", docs.step_docs_contract), "docs_embed": ("docs", docs.step_docs_embed),
}


class StepRequest(BaseModel):
    airflow_run_id: str = Field(min_length=1, max_length=250)


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/metrics")
def prom() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/steps/{step}", dependencies=[auth])
def run_step(step: str, req: StepRequest):
    if step not in STEPS:
        raise HTTPException(404, f"bước không tồn tại: {step}")
    domain, fn = STEPS[step]
    lock = LOCKS[domain]
    if not lock.acquire(timeout=240):
        raise HTTPException(409, f"luồng {domain} đang bận")
    try:
        result = fn(req.airflow_run_id)
        metrics.STEPS.labels(step=step, outcome="ok").inc()
        metrics.STEP_LAST_SUCCESS.labels(step=step).set_to_current_time()
        return {"step": step, **result}
    except cdc.ContractViolation as e:                       # 422: Airflow fail KHÔNG retry, Gold không công bố
        metrics.STEPS.labels(step=step, outcome="failed").inc()
        failed = [{k: f.get(k) for k in ("dataset", "check", "violations", "description")} for f in e.report["failed"]]
        return JSONResponse(status_code=422, content={"step": step, "message": str(e), "failed": failed})
    except Exception as e:                                   # lỗi khác: 500, Airflow được retry
        metrics.STEPS.labels(step=step, outcome="error").inc()
        log.error("step %s lỗi: %s\n%s", step, e, traceback.format_exc())
        try:
            lineage.emit(step, "FAIL", req.airflow_run_id, error=str(e))
        except Exception:                                    # noqa: BLE001 - không để lỗi lineage che lỗi gốc
            pass
        raise HTTPException(500, f"{type(e).__name__}: {str(e)[:300]}")
    finally:
        lock.release()


# ------------------------------------------------------------------ đọc dữ liệu ĐÃ CÔNG BỐ
_cache: dict[tuple[str, int], dict] = {}


def _published(path: str, key: str, version_field: str) -> tuple[dict, int, dict]:
    m = cdc.manifest()
    if not m or m.get(version_field) is None:
        raise HTTPException(503, "Gold chưa được công bố")
    v = int(m[version_field])
    if (path, v) not in _cache:
        t = lake.read(path, v)
        _cache.clear() if len(_cache) > 8 else None
        _cache[(path, v)] = {r[key]: r for r in t.to_pylist()} if t is not None else {}
    return _cache[(path, v)], v, m


@app.get("/publication", dependencies=[read_auth])
def publication() -> dict:
    m = cdc.manifest()
    if not m:
        raise HTTPException(503, "Gold chưa được công bố")
    return m


@app.get("/facts/{account_id}", dependencies=[read_auth])
def facts(account_id: str) -> dict:
    rows, v, m = _published("gold/account_facts", "account_id", "gold_version")
    if account_id not in rows:
        raise HTTPException(404, f"không có {account_id} trong Gold v{v}")
    return {**rows[account_id], "gold_version": v, "published_at": m["published_at"]}


@app.get("/gold/account_facts", dependencies=[read_auth])
def account_facts(region: str | None = None, segment: str | None = None, limit: int = Query(20, ge=1, le=200)) -> dict:
    """Danh sách account_facts đã công bố, sắp theo doanh thu xác nhận giảm dần (lọc vùng/phân khúc)."""
    rows, v, m = _published("gold/account_facts", "account_id", "gold_version")
    sel = [r for r in rows.values() if (region is None or str(r.get("region", "")).casefold() == region.casefold())
           and (segment is None or r.get("segment") == segment)]
    sel.sort(key=lambda r: (-(r.get("confirmed_total_vnd") or 0), r["account_id"]))
    return {"gold_version": v, "published_at": m["published_at"], "total_matched": len(sel), "rows": sel[:limit]}


@app.get("/gold/region_summary", dependencies=[read_auth])
def region_summary() -> dict:
    rows, v, m = _published("gold/region_summary", "region", "region_summary_version")
    return {"gold_version": m["gold_version"], "region_summary_version": v, "published_at": m["published_at"],
            "regions": list(rows.values())}


@app.get("/tables", dependencies=[read_auth])
def tables() -> dict:
    out = {}
    for p in ("bronze/cdc", "silver/accounts", "silver/orders", "silver/credit_requests", "gold/account_facts",
              "gold/region_summary", "bronze/documents", "silver/documents"):
        t = lake.table(p)
        out[p] = None if t is None else {"version": t.version(), "rows": lake.read(p).num_rows}
    return {"tables": out, "published": cdc.manifest()}


@app.get("/lineage/events", dependencies=[read_auth])
def lineage_events(limit: int = 20) -> dict:
    return {"events": lineage.recent(limit)}


@app.get("/contracts/latest", dependencies=[read_auth])
def contracts_latest() -> dict:
    return {s: lake.get_json(f"contracts/latest-{s}.json") for s in ("contract", "docs_contract")}
