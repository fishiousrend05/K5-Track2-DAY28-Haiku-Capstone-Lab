"""Chạy data contract (YAML kiểu ODCS v3) trên các view DuckDB.

Mỗi quy tắc `quality` loại `sql` là một câu truy vấn TRẢ VỀ CÁC DÒNG VI PHẠM; đạt khi số dòng = mustBe (0).
Các dòng vi phạm (tối đa SAMPLE) được ghi vào quarantine làm bằng chứng.
"""
from __future__ import annotations

from pathlib import Path

import duckdb
import yaml

SAMPLE = 100


def load(contracts_dir: str, names: list[str]) -> list[dict]:
    out = []
    for name in names:
        doc = yaml.safe_load(Path(contracts_dir, f"{name}.yaml").read_text(encoding="utf-8"))
        out.append(doc)
    return out


def run(con: duckdb.DuckDBPyConnection, contracts: list[dict]) -> dict:
    checks, failed = [], []
    for c in contracts:
        for obj in c.get("schema", []):
            dataset = obj["name"]
            for rule in obj.get("quality", []):
                if rule.get("type") != "sql":
                    continue
                must = int(rule.get("mustBe", 0))
                try:
                    cur = con.execute(rule["query"])
                    cols = [d[0] for d in cur.description]
                    rows = cur.fetchall()
                    n, err = len(rows), None
                except duckdb.Error as e:            # câu kiểm lỗi cũng là vi phạm (không được im lặng cho qua)
                    cols, rows, n, err = [], [], -1, str(e)[:500]
                item = {
                    "contract": c.get("id"), "dataset": dataset, "check": rule["name"],
                    "description": rule.get("description", ""), "violations": n, "mustBe": must,
                    "passed": n == must,
                }
                if err:
                    item["error"] = err
                if not item["passed"]:
                    item["sample"] = [dict(zip(cols, map(_plain, r))) for r in rows[:SAMPLE]]
                    failed.append(item)
                checks.append(item)
    return {"checks": len(checks), "passed": len(checks) - len(failed), "failed": failed,
            "results": [{k: v for k, v in i.items() if k != "sample"} for i in checks]}


def _plain(v):
    return v if isinstance(v, (int, float, str, bool, type(None))) else str(v)
