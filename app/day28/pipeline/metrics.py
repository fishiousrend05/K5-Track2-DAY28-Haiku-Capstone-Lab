"""Metrics Prometheus của pipeline (tên cố định theo API-SPEC)."""
from prometheus_client import Counter, Gauge

STEPS = Counter("day28_pipeline_steps_total", "Số lần chạy bước pipeline", ["step", "outcome"])
GOLD_VERSION = Gauge("day28_pipeline_gold_version", "Phiên bản Gold đã công bố")
PUBLISHED = Gauge("day28_pipeline_published_seconds", "Thời điểm công bố Gold gần nhất (unix giây)")
CDC_DELAY = Gauge("day28_pipeline_cdc_delay_seconds", "Độ trễ CDC đầu-cuối của lần công bố gần nhất (sự kiện cũ nhất chưa công bố -> công bố)")
CONTRACT_VIOLATIONS = Counter("day28_pipeline_contract_violations_total", "Số lần kiểm tra contract không đạt",
                              ["dataset", "check"])
QUARANTINED = Counter("day28_pipeline_quarantined_total", "Số bản ghi đưa vào quarantine", ["stage"])
DOCS_INDEXED = Gauge("day28_pipeline_docs_indexed", "Số tài liệu đang có trong Qdrant")
