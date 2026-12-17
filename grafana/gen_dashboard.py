#!/usr/bin/env python3
"""Sinh grafana/dashboards/day28-overview.json (17 panel, docs/CP6-DESIGN.md mục 6). Chạy lại sau khi sửa:
    python3 grafana/gen_dashboard.py
Mỗi panel có đúng các `expr` mà verify-cp6 chạy lại để đếm panel có dữ liệu."""
from __future__ import annotations

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "prom"}
PANELS: list[dict] = []


def panel(title: str, kind: str, targets: list[tuple[str, str]], w: int, h: int, unit: str = "short",
          desc: str = "", **opts) -> None:
    PANELS.append({"title": title, "type": kind, "unit": unit, "desc": desc, "w": w, "h": h,
                   "targets": targets, **opts})


# ---- hàng 1: sức khỏe tổng
panel("Target Prometheus up", "stat", [("sum(up)", "up"), ("count(up)", "tổng")], 4, 4,
      desc="Số job scrape được / tổng (cần 10/10)")
panel("Alert đang firing", "stat", [('count(ALERTS{alertstate="firing"}) or vector(0)', "firing")], 4, 4,
      thresholds=[(None, "green"), (1, "red")])
panel("SLO sẵn sàng agent (30 phút)", "stat", [("slo:agent_availability:ratio_30m", "sẵn sàng")], 4, 4,
      unit="percentunit", desc="1 - lỗi/tổng lượt chat; trống khi không có traffic (không phải lỗi)",
      thresholds=[(None, "red"), (0.99, "green")])
panel("Phiên bản Gold đã công bố", "stat", [("day28_pipeline_gold_version", "gold_version")], 4, 4)
panel("Tuổi nhịp tim bronze", "stat", [("slo:pipeline_bronze_heartbeat_age:seconds", "tuổi")], 4, 4, unit="s",
      desc="Giây từ lần bronze chạy ok gần nhất; > 180 s -> PipelineStalled", thresholds=[(None, "green"), (180, "red")])
panel("Độ trễ CDC đầu-cuối", "stat", [("day28_pipeline_cdc_delay_seconds", "cdc_delay")], 4, 4, unit="s",
      thresholds=[(None, "green"), (300, "orange")])
# ---- hàng 2: agent
panel("Lượt chat theo kết quả", "timeseries",
      [("sum by (outcome) (rate(day28_agent_chats_total[$__rate_interval]))", "{{outcome}}")], 8, 8, unit="reqps")
panel("Độ trễ chat p50 / p95", "timeseries",
      [("histogram_quantile(0.5, sum by (le) (rate(day28_agent_chat_seconds_bucket[5m])))", "p50"),
       ("histogram_quantile(0.95, sum by (le) (rate(day28_agent_chat_seconds_bucket[5m])))", "p95")], 8, 8, unit="s")
panel("Công cụ agent (1 giờ) theo tên và kết quả", "barchart",
      [("sum by (tool, outcome) (increase(day28_agent_tool_calls_total[1h]))", "{{tool}} {{outcome}}")], 8, 8,
      instant=True)
# ---- hàng 3: phân quyền, MCP, sandbox
panel("Bị từ chối theo vai trò (lớp 1 agent-api + lớp 2 MCP)", "timeseries",
      [("sum by (role, tool) (day28_agent_tool_denied_total)", "agent {{role}} {{tool}}"),
       ("sum by (role, tool) (day28_mcp_tool_denied_total)", "mcp {{role}} {{tool}}")], 8, 8)
panel("Độ trễ công cụ MCP p95", "timeseries",
      [("histogram_quantile(0.95, sum by (le, tool) (rate(day28_mcp_tool_seconds_bucket[5m])))", "{{tool}}"),
       ("sum by (server) (day28_mcp_tool_calls_total)", "tổng gọi {{server}}")], 8, 8, unit="s")
panel("Sandbox theo kết quả (ok / error / timeout / oom)", "barchart",
      [("sum by (outcome) (day28_sandbox_runs_total)", "{{outcome}}")], 8, 8, instant=True)
# ---- hàng 4: LLM gateway
panel("Request LiteLLM theo route và mã HTTP", "timeseries",
      [("sum by (route, status_code) (increase(litellm_proxy_total_requests_metric_total[$__rate_interval]))",
        "{{route}} {{status_code}}")], 8, 8)
panel("Token và chi phí LLM theo model", "timeseries",
      [('sum by (model) (litellm_total_tokens_metric_total{model!~"MCP.*"})', "token {{model}}"),
       ('sum by (model) (litellm_spend_metric_total{model!~"MCP.*"})', "USD {{model}}")], 8, 8)
panel("A2A research-agent theo kết quả", "barchart",
      [("sum by (outcome) (day28_a2a_tasks_total)", "{{outcome}}")], 8, 8, instant=True)
# ---- hàng 5: pipeline
panel("Bước pipeline (1 giờ) theo kết quả", "barchart",
      [("sum by (step, outcome) (increase(day28_pipeline_steps_total[1h]))", "{{step}} {{outcome}}")], 12, 8,
      instant=True)
panel("Contract vi phạm và quarantine", "timeseries",
      [("sum by (dataset, check) (day28_pipeline_contract_violations_total)", "vi phạm {{dataset}} {{check}}"),
       ("sum by (stage) (day28_pipeline_quarantined_total)", "quarantine {{stage}}"),
       ("day28_pipeline_docs_indexed", "tài liệu trong Qdrant")], 12, 8)


def build() -> dict:
    out, x, y, row_h = [], 0, 0, 0
    for i, p in enumerate(PANELS, 1):
        if x + p["w"] > 24:
            x, y = 0, y + row_h
            row_h = 0
        fc = {"defaults": {"unit": p["unit"]}, "overrides": []}
        if "thresholds" in p:
            fc["defaults"]["thresholds"] = {"mode": "absolute", "steps": [
                {"color": c, "value": v} for v, c in p["thresholds"]]}
            fc["defaults"]["color"] = {"mode": "thresholds"}
        targets = [{"datasource": DS, "refId": chr(65 + j), "expr": e, "legendFormat": lg,
                    "instant": bool(p.get("instant") or p["type"] == "stat"), "range": not (p.get("instant") or p["type"] == "stat")}
                   for j, (e, lg) in enumerate(p["targets"])]
        opts = {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}, "colorMode": "value",
                "graphMode": "none", "textMode": "auto"} if p["type"] == "stat" else \
               {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                "tooltip": {"mode": "multi", "sort": "desc"}}
        if p["type"] == "barchart":
            opts.update({"xField": "Time", "orientation": "horizontal", "showValue": "auto"})
        out.append({"id": i, "title": p["title"], "description": p["desc"], "type": p["type"], "datasource": DS,
                    "gridPos": {"x": x, "y": y, "w": p["w"], "h": p["h"]}, "targets": targets,
                    "fieldConfig": fc, "options": opts,
                    **({"transformations": [{"id": "reduce", "options": {"reducers": ["lastNotNull"]}}]}
                       if p["type"] == "barchart" else {})})
        x += p["w"]
        row_h = max(row_h, p["h"])
    return {"uid": "day28-overview", "title": "Day28 · Tổng quan", "tags": ["day28", "slo"], "timezone": "browser",
            "schemaVersion": 41, "version": 1, "editable": False, "refresh": "30s",
            "time": {"from": "now-3h", "to": "now"}, "panels": out, "templating": {"list": []},
            "annotations": {"list": [{"builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                                      "enable": True, "hide": True, "name": "Annotations & Alerts", "type": "dashboard"}]}}


if __name__ == "__main__":
    dst = Path(__file__).resolve().parent / "dashboards" / "day28-overview.json"
    dst.write_text(json.dumps(build(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"{dst.name}: {len(PANELS)} panel")
