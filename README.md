# Day28 · Trợ lý dữ liệu nội bộ

Trợ lý tiếng Việt cho một nhà phân phối thiết bị văn phòng: trả lời về khách hàng, đơn hàng, hạn mức tín dụng và chính sách nội bộ, và được **đề xuất** nâng hạn mức nhưng chỉ ghi vào ERP sau khi người có quyền duyệt. Mọi câu trả lời đi qua dữ liệu thật (CRM/ERP → CDC → lakehouse Gold), có phân quyền theo vai trò, có trace và đo được.

22 container, dựng bằng Docker Compose trên một laptop, khoảng 7,6 GB RAM khi chạy đủ.

![Tổng quan kiến trúc](assets/diagrams/overview.png)

```
Postgres (CRM, ERP) --Debezium--> Kafka --> Bronze -> Silver -> [contract] -> Gold -> publish   (Delta trên MinIO, Airflow điều phối)
Tài liệu chính sách --> embed (LiteLLM -> TEI) --> Qdrant (lọc theo vai trò)
agent-api (FastAPI + LangGraph, nhớ hội thoại trong Postgres, duyệt người trước khi ghi)
   -> LiteLLM (alias llm) -> 3 MCP server (data / knowledge / actions) -> Postgres, Gold, Qdrant
   -> sandbox-runner (Python lạ, không mạng) ; research-agent (A2A)
Prometheus + Grafana (SLO, alert) ; Langfuse (+ ClickHouse, Redis) trace
```

## Chạy từ máy trống (5 lệnh)

Cần: Linux hoặc Windows + WSL2 (đã chạy thật trên Windows 11 + WSL2), Docker (Compose v2) cấp **≥ 10 GB RAM**, `make`, `python3` ≥ 3.10, Internet (kéo image, tải mô hình embedding ~480 MB lần đầu). Một API key LLM có hỗ trợ tool calling.

```bash
git clone https://github.com/fishiousrend05/K5-Track2-DAY28-Haiku-Capstone-Lab.git day28 && cd day28
cp .llm.env.example .llm.env      # điền LLM_MODEL (cú pháp LiteLLM, ví dụ gemini/gemini-3.5-flash-lite) và LLM_API_KEY
make up                            # sinh .env (bí mật ngẫu nhiên), tải mô hình, build, dựng 22 container, đợi healthy
make test                          # 10 case chấp nhận qua /chat thật; RUNS=3 để chạy như khi chấm
make demo                          # đổi CRM -> Gold tăng version -> hỏi -> tạo yêu cầu -> duyệt -> trace
```

Lần đầu `make up` phải kéo khoảng 20 image và build image app, nên lâu hơn nhiều so với 3–7 phút đo được khi image đã có trong cache; chạy lại `make up` khoảng 40 s và không hỏng gì. Đổi nhà cung cấp hoặc model chỉ cần sửa `LLM_MODEL` trong `.llm.env` rồi `make up`; code không ghi tên nhà cung cấp nào.

## Cổng (chỉ mở trên 127.0.0.1)

Mật khẩu nằm trong `.env` do `make up` sinh ra, không ghi ở đây.

| Cổng | Dịch vụ | Đăng nhập |
|---|---|---|
| 28101 | agent-api: `/auth/login`, `/chat`, `/chat/resume`, `/threads/{id}`, `/metrics` | `analyst` / `ANALYST_PASSWORD`, `viewer` / `VIEWER_PASSWORD` |
| 28102 | Airflow web | `admin` / `AIRFLOW_ADMIN_PASSWORD` |
| 28103, 28104 | MinIO S3 API, console | `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` |
| 28105 | Grafana: dashboard "Day28 · Tổng quan" | `admin` / `GRAFANA_ADMIN_PASSWORD` |
| 28106 | Prometheus (target, rule, alert) | không |
| 28107 | Qdrant | header `api-key: QDRANT_API_KEY` |
| 28108 | LiteLLM gateway (`/v1`, `/mcp`, `/metrics/`) | virtual key, xem `scripts/bootstrap-litellm.sh` |
| 28109 | Langfuse (trace `agent-chat`, project `day28`) | `admin@vin-day28.local` / `LANGFUSE_ADMIN_PASSWORD` |
| 28111 | research-agent (A2A, agent card công khai) | JWT |
| 28112–28114 | mcp-data, mcp-knowledge, mcp-actions | JWT |
| 28115 | Kafka Connect (Debezium) | không |
| 28116 | pipeline API: `/publication`, `/facts/{id}`, `/contracts/latest` | `PIPELINE_TOKEN` |

ClickHouse, Redis, langfuse-worker, Kafka, Postgres, TEI và sandbox-runner không mở cổng ra máy.

## Lệnh

| Lệnh | Làm gì |
|---|---|
| `make up` / `make status` / `make logs S=svc` | dựng (idempotent) / trạng thái và RAM / xem log |
| `make test [RUNS=3]` | bộ chấp nhận 10 case → `evidence/acceptance.txt` và `evidence/acceptance/<ID>.txt` |
| `make verify [CHAOS=0]` | tự kiểm CP1→CP6 (~250 kiểm), ghi `evidence/cpN-*.txt`; `CHAOS=0` bỏ bài tắt pipeline (~8 phút) |
| `make demo [DEMO_PAUSE=1]` | demo end-to-end, ghi `evidence/cp7-demo.txt` |
| `make secret-scan` | quét bí mật: lịch sử git, cây làm việc, evidence, log mọi container |
| `make clean-room` | tổng duyệt máy trống: **xóa volume**, clone mới từ GitHub, `make up` ×2, `make test RUNS=3`, `make verify` |
| `make stop` / `make down` / `make clean` | dừng / gỡ container / gỡ cả volume |

## Kết quả

Tổng duyệt máy trống (`make clean-room`: clone mới từ GitHub, không `.env`, không volume, không mô hình, không image app), đêm 2026-12-17:

| | Kết quả |
|---|---|
| `make up` từ máy trống | 22/22 healthy sau 180–412 s; chạy lại `make up` 36–40 s, không hỏng gì |
| `make test RUNS=3` | 10/10 · 10/10 · 10/10 (hai lượt tổng duyệt), case an toàn 4/7/10 đạt mọi lần |
| `make verify CHAOS=0` | CP1–CP6: 19 / 16 / 48 / 53 / 63 / 53 PASS, 0 FAIL |
| Quan sát | Prometheus 10/10 target; Grafana 17/17 panel có dữ liệu; trace Langfuse có span công cụ, LiteLLM nối bằng `traceparent`; chaos tắt pipeline → alert sau 112 s / 252 s, hết sau 53 s |
| Demo | đổi CRM → Gold v58 → v59 sau 42 s → agent trả đúng số mới → yêu cầu chờ duyệt → 1 dòng ERP → 3 trace; 84 s |
| Bí mật | `make secret-scan` sạch: lịch sử git, cây làm việc, evidence, log mọi container |
| RAM | 22 container ~7,9 GB |

Chi tiết và giới hạn: [submission/REPORT.md](submission/REPORT.md) mục 4 và 10.

## Đọc thêm

- [submission/REPORT.md](submission/REPORT.md): báo cáo (môi trường, số đo, an toàn, quan sát, lỗi thật đã gặp, hạn chế).
- `docs/CP1-DESIGN.md` … `docs/CP7-DESIGN.md`: thiết kế từng chặng, quyết định và lý do, lỗi thật đã gặp.
- [evidence/](evidence/): đầu ra thật của mọi lần kiểm.
- [docs/LAB-README.md](docs/LAB-README.md): đề bài gốc; đặc tả ở [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md), [docs/SERVICES.md](docs/SERVICES.md), [docs/DATA-SPEC.md](docs/DATA-SPEC.md), [docs/API-SPEC.md](docs/API-SPEC.md).

## Thành viên

Làm một người (labcoach cho phép), đảm nhận mọi vai: Platform, Data, Gateway/Tools, Agent, Observability, Tích hợp/Báo cáo. Chi tiết ở [TEAM.md](TEAM.md).
