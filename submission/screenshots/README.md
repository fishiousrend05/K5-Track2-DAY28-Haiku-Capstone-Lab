# Ảnh chụp (chụp thật từ trình duyệt, sau `make up`, `make test` và `make demo`)

Mật khẩu lấy trong `.env`. Trước khi lưu, xem lại ảnh: không để lộ mật khẩu, khóa (`sk-…`, `pk-lf-…`), token JWT (`eyJ…`).

| Tệp | Mở | Cần thấy |
|---|---|---|
| `grafana-dashboard.png` | http://127.0.0.1:28105/d/day28-overview (đăng nhập `admin`), khoảng thời gian "Last 1 hour" | các panel có số liệu: target up, SLO, chat theo kết quả, p50/p95, công cụ, LiteLLM, pipeline |
| `prometheus-targets.png` | http://127.0.0.1:28106/targets | 10/10 target `UP` |
| `prometheus-alert-chaos.png` (nên có) | http://127.0.0.1:28106/alerts trong lúc `make verify-cp6` tắt pipeline | `ScrapeDown` và `PipelineStalled` ở trạng thái FIRING |
| `langfuse-trace.png` | đường dẫn trace đầu tiên in trong `evidence/cp7-demo.txt` (đăng nhập `admin@vin-day28.local`) | cây span: `agent-chat` → LangGraph → `query_gold` (TOOL) → các `litellm_request` lồng bên trong |
| `langfuse-sessions.png` | đường dẫn "danh sách session" trong `evidence/cp7-demo.txt` | 3 trace của demo: hỏi, tạo yêu cầu, duyệt |
| `langfuse-approval.png` (nên có) | trace thứ hai hoặc thứ ba của demo | span `create_credit_request` và output `approval_required` / mã `R-…` |

Nếu khung metadata của span LiteLLM hiện `user_api_key_…` dạng chuỗi dài, thu gọn khung đó hoặc che đi trước khi chụp.
