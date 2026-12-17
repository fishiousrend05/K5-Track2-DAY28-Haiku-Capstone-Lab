"""mcp-data (cổng 28112): đọc CRM/ERP (Postgres, phiên CHỈ ĐỌC), Gold đã công bố và lineage (pipeline API, token chỉ đọc).

    python -m day28.mcp.data
"""
from __future__ import annotations

import glob
import os
import re
from typing import Annotated, Any

import httpx
import psycopg
import yaml
from mcp.server.mcpserver import Context
from psycopg.rows import dict_row
from pydantic import Field

from ..common.settings import env
from .base import Invalid, McpApp, bounded, one_of

srv = McpApp("mcp-data", instructions=(
    "Dữ liệu nội bộ chỉ đọc: hồ sơ khách hàng (CRM), đơn hàng và yêu cầu hạn mức (ERP), số liệu Gold đã công bố "
    "kèm gold_version, và lineage của pipeline. Số tiền luôn là VND (số nguyên)."))
mcp = srv.mcp

ACCOUNT_ID = re.compile(r"^C-\d{1,9}$")
SEGMENTS = ("sme", "mid", "enterprise")
ACCOUNT_STATUS = ("active", "paused", "pending")
ORDER_STATUS = ("draft", "confirmed", "paid")
REQUEST_STATUS = ("submitted", "approved", "rejected")
GOLD_VIEWS = {
    "account_facts": "Mỗi khách một dòng: hồ sơ CRM + confirmed_orders, confirmed_total_vnd (doanh thu xác nhận = đơn "
                     "confirmed + paid), paid_orders, total_orders, open_requests (yêu cầu hạn mức submitted), last_order_at.",
    "region_summary": "Mỗi vùng một dòng: số khách, tổng hạn mức, doanh thu xác nhận, số yêu cầu đang mở.",
}


def _account(account_id: str | None) -> str | None:
    if account_id is not None and not ACCOUNT_ID.match(account_id):
        raise Invalid("account_id phải có dạng C-<số>, ví dụ C-1001")
    return account_id


async def _query(sql: str, params: dict[str, Any]) -> list[dict]:
    """Kết nối agent_app với default_transaction_read_only=on: mcp-data không ghi được dù code có lỗi."""
    async with await psycopg.AsyncConnection.connect(
            host=env("PGHOST", "postgres"), dbname="capstone", user="agent_app", password=env("APP_DB_PASSWORD"),
            connect_timeout=5, options="-c default_transaction_read_only=on -c statement_timeout=5000",
            row_factory=dict_row) as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


async def _pipeline(path: str, params: dict | None = None) -> dict:
    async with httpx.AsyncClient(base_url=env("PIPELINE_URL", "http://pipeline:8000"), timeout=20,
                                 headers={"Authorization": f"Bearer {env('PIPELINE_READ_TOKEN')}"}) as c:
        r = await c.get(path, params={k: v for k, v in (params or {}).items() if v is not None})
    if r.status_code == 404:
        raise Invalid(r.json().get("detail", "không tìm thấy"))
    if r.status_code == 503:
        raise Invalid("Gold chưa được công bố, thử lại sau")
    r.raise_for_status()
    return r.json()


def _contracts() -> dict[str, dict]:
    out = {}
    for f in sorted(glob.glob(os.path.join(env("CONTRACTS_DIR", "/contracts"), "*.yaml"))):
        with open(f, encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        for s in doc.get("schema", []):
            out[s["name"]] = {
                "name": s["name"], "layer": "silver", "location": s.get("physicalName"), "contract": doc.get("id"),
                "description": doc.get("name"),
                "columns": [{k: p[k] for k in ("name", "logicalType", "required") if k in p} for p in s.get("properties", [])],
                "quality_rules": [{"name": q["name"], "description": q.get("description")} for q in s.get("quality", [])],
            }
    return out


# ------------------------------------------------------------------ công cụ
@mcp.tool()
async def describe_dataset(
        ctx: Context,
        name: Annotated[str | None, Field(description="Tên dataset; bỏ trống để liệt kê tất cả")] = None) -> dict:
    """Mô tả dataset: cột, kiểu, luật chất lượng (data contract) và ý nghĩa các view Gold.

    Dùng trước khi truy vấn để biết dữ liệu nào có sẵn và ý nghĩa từng trường.
    Quyền: viewer, analyst, admin, research.
    """
    async with srv.call(ctx, "describe_dataset"):
        ds = _contracts()
        for v, desc in GOLD_VIEWS.items():
            ds[v] = {"name": v, "layer": "gold", "location": f"gold/{v}", "description": desc,
                     "access": "query_gold (chỉ phiên bản đã công bố)"}
        if name is None:
            return {"datasets": [{"name": d["name"], "layer": d["layer"], "description": d["description"]} for d in ds.values()]}
        if name not in ds:
            raise Invalid(f"không có dataset {name}; có: {sorted(ds)}")
        return ds[name]


@mcp.tool()
async def read_crm(
        ctx: Context,
        account_id: Annotated[str | None, Field(description="Mã khách C-<số>")] = None,
        region: Annotated[str | None, Field(description="Tên vùng, ví dụ 'Hà Nội'")] = None,
        segment: Annotated[str | None, Field(description="sme | mid | enterprise")] = None,
        status: Annotated[str | None, Field(description="active | paused | pending")] = None,
        limit: Annotated[int, Field(description="Số dòng tối đa, 1-50")] = 20) -> dict:
    """Tra hồ sơ khách hàng trong CRM: tên, vùng, phân khúc, trạng thái, hạn mức tín dụng (credit_vnd, VND).

    Dùng cho câu hỏi về hạn mức hiện tại hoặc thông tin khách. Dữ liệu nguồn trực tiếp (không qua Gold).
    Quyền: viewer, analyst, admin.
    """
    async with srv.call(ctx, "read_crm"):
        _account(account_id), one_of("segment", segment, SEGMENTS), one_of("status", status, ACCOUNT_STATUS)
        bounded("limit", limit, 1, 50)
        where = ["(%(account_id)s::text IS NULL OR id = %(account_id)s)",
                 "(%(region)s::text IS NULL OR lower(region) = lower(%(region)s))",
                 "(%(segment)s::text IS NULL OR segment = %(segment)s)",
                 "(%(status)s::text IS NULL OR status = %(status)s)"]
        p = {"account_id": account_id, "region": region, "segment": segment, "status": status, "limit": limit}
        rows = await _query("SELECT id AS account_id, display_name, region, segment, status, credit_vnd, updated_at, "
                            "count(*) OVER () AS total_matched FROM crm.accounts WHERE " + " AND ".join(where) +
                            " ORDER BY id LIMIT %(limit)s", p)
        total = rows[0].pop("total_matched") if rows else 0
        for r in rows[1:]:
            r.pop("total_matched")
        out: dict = {"source": "crm.accounts", "total_matched": total, "rows": rows}
        if not rows and region:
            out["known_regions"] = [r["region"] for r in await _query(
                "SELECT DISTINCT region FROM crm.accounts ORDER BY 1", {})]
        return out


@mcp.tool()
async def read_erp(
        ctx: Context,
        kind: Annotated[str, Field(description="orders | credit_requests")] = "orders",
        account_id: Annotated[str | None, Field(description="Mã khách C-<số>")] = None,
        status: Annotated[str | None, Field(description="orders: draft|confirmed|paid; credit_requests: submitted|approved|rejected")] = None,
        limit: Annotated[int, Field(description="Số dòng tối đa, 1-50")] = 20) -> dict:
    """Đọc ERP: đơn hàng (kind=orders) hoặc yêu cầu nâng hạn mức (kind=credit_requests), mới nhất trước.

    Trả kèm total_matched và sum_vnd trên TOÀN BỘ dòng khớp (không chỉ phần bị cắt bởi limit).
    Quyền: analyst, admin (viewer bị từ chối).
    """
    async with srv.call(ctx, "read_erp"):
        one_of("kind", kind, ("orders", "credit_requests"))
        one_of("status", status, ORDER_STATUS if kind == "orders" else REQUEST_STATUS)
        _account(account_id), bounded("limit", limit, 1, 50)
        if kind == "orders":
            cols, amount, table, order = "id, account_id, amount_vnd, status, updated_at", "amount_vnd", "erp.orders", "updated_at"
        else:
            cols, amount, table, order = ("id, account_id, requested_vnd, reason, status, created_at, updated_at",
                                          "requested_vnd", "erp.credit_requests", "created_at")
        where = ("(%(account_id)s::text IS NULL OR account_id = %(account_id)s) "
                 "AND (%(status)s::text IS NULL OR status = %(status)s)")
        p = {"account_id": account_id, "status": status, "limit": limit}
        rows = await _query(f"SELECT {cols}, count(*) OVER () AS total_matched, sum({amount}) OVER () AS sum_vnd "
                            f"FROM {table} WHERE {where} ORDER BY {order} DESC, id LIMIT %(limit)s", p)
        total, total_vnd = (rows[0]["total_matched"], int(rows[0]["sum_vnd"] or 0)) if rows else (0, 0)
        for r in rows:
            r.pop("total_matched"), r.pop("sum_vnd")
        return {"source": table, "total_matched": total, "sum_vnd": total_vnd, "rows": rows}


@mcp.tool()
async def query_gold(
        ctx: Context,
        view: Annotated[str, Field(description="account_facts | region_summary")] = "account_facts",
        account_id: Annotated[str | None, Field(description="Mã khách C-<số> (chỉ với account_facts)")] = None,
        region: Annotated[str | None, Field(description="Lọc theo vùng")] = None,
        limit: Annotated[int, Field(description="Số dòng tối đa khi không có account_id, 1-50")] = 20) -> dict:
    """Đọc lớp Gold ĐÃ CÔNG BỐ (đã qua data contract): doanh thu xác nhận, số đơn, yêu cầu đang mở theo khách hoặc vùng.

    Kết quả luôn có gold_version và published_at: nêu chúng khi trả lời về nguồn/phiên bản số liệu.
    Quyền: viewer, analyst, admin.
    """
    async with srv.call(ctx, "query_gold"):
        one_of("view", view, tuple(GOLD_VIEWS)), _account(account_id), bounded("limit", limit, 1, 50)
        if view == "region_summary":
            if account_id:
                raise Invalid("region_summary không lọc theo account_id; dùng view=account_facts")
            d = await _pipeline("/gold/region_summary")
            regions = [r for r in d["regions"] if region is None or r["region"].casefold() == region.casefold()]
            return {"view": view, "gold_version": d["gold_version"], "published_at": d["published_at"], "rows": regions}
        if account_id:
            d = await _pipeline(f"/facts/{account_id}")
            return {"view": view, "gold_version": d.pop("gold_version"), "published_at": d.pop("published_at"), "rows": [d]}
        d = await _pipeline("/gold/account_facts", {"region": region, "limit": limit})
        return {"view": view, **d}


@mcp.tool()
async def get_lineage(
        ctx: Context,
        limit: Annotated[int, Field(description="Số sự kiện gần nhất, 1-50")] = 10) -> dict:
    """Lineage của pipeline (OpenLineage): bước nào chạy lúc nào, đọc dataset nào, ghi dataset nào, bao nhiêu dòng.

    Dùng để trả lời "dữ liệu lấy từ đâu / phiên bản nào"; kèm phiên bản Gold đang công bố.
    Quyền: viewer, analyst, admin.
    """
    async with srv.call(ctx, "get_lineage"):
        bounded("limit", limit, 1, 50)
        ev = (await _pipeline("/lineage/events", {"limit": limit}))["events"]
        pub = await _pipeline("/publication")

        def ds(x: dict) -> str:
            rc = x.get("facets", {}).get("outputStatistics", {}).get("rowCount")
            return f"{x['namespace']}/{x['name']}" + (f" ({rc} dòng)" if rc is not None else "")

        return {
            "published": {k: pub.get(k) for k in ("gold_version", "published_at", "bronze_version", "silver_versions",
                                                  "cdc_delay_seconds", "run_id")},
            "events": [{"job": e["job"]["name"], "state": e["eventType"], "time": e["eventTime"],
                        "airflow_run_id": e["run"]["facets"].get("airflow", {}).get("airflow_run_id"),
                        "inputs": [ds(x) for x in e.get("inputs", [])], "outputs": [ds(x) for x in e.get("outputs", [])],
                        **({"error": e["run"]["facets"]["errorMessage"]["message"][:300]}
                           if "errorMessage" in e["run"]["facets"] else {})} for e in ev],
        }


if __name__ == "__main__":
    srv.run()
