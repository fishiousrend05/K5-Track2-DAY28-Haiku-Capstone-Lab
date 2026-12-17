# CP1 · Core: phân tích và thiết kế

## 1. Phạm vi và tiêu chí đạt

| Thành phần | Yêu cầu (PHASES/SERVICES) | Cách tự kiểm (`make verify`) |
|---|---|---|
| postgres | pgvector pg16, `wal_level=logical`, vai trò tối thiểu quyền, 5 DB, schema nguồn | `pg_isready`; `\dx` có `vector`; `SHOW wal_level` = logical; liệt kê vai trò, bảng, publication |
| minio | 3 bucket `lake`, `artifacts`, `langfuse` | `mc ls` thấy đủ 3 bucket |
| qdrant | bật API key | thiếu `api-key` -> 401; có key -> 200 |
| embedding | OpenAI `/v1/embeddings`, 384 chiều, offline, mạng nội bộ `models` | qua LiteLLM alias `embed`: vector dài đúng 384 |
| litellm | alias `llm` + `embed`, virtual key có ngân sách, metrics | `/health/liveliness` 200; key sai -> 401; chat qua `llm` có trả lời; embed ghi spend log; `/metrics/` có `litellm_*` |

Bằng chứng: `evidence/cp1-core.txt` (do `make verify` sinh ra, có thời điểm, không chứa bí mật).

## 2. Quyết định thiết kế

| # | Quyết định | Lý do |
|---|---|---|
| D1 | **Embedding dùng Text Embeddings Inference (TEI CPU)** thay cho vLLM, service tên `embedding`. Có sẵn `compose.vllm.yaml` để đổi lại vLLM | Laptop 16 GB: vLLM CPU khoảng 3,5 GiB, TEI với MiniLM chưa tới 1 GiB. Đặc tả cho phép thay nếu giữ alias `embed` và 384 chiều (ghi vào báo cáo) |
| D2 | Mô hình `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, tải bằng `make models` vào `./models` (gitignored), mount chỉ đọc, `HF_HUB_OFFLINE=1` | Đa ngôn ngữ (có tiếng Việt), 384 chiều, chạy được offline |
| D3 | **Mọi service gắn profile** (`core`, `data`, `agents`, `obs`); `make up` mặc định bật tất cả, `make up PROFILES=core` chỉ bật phần cần | Máy yếu thì bật từng phần, máy chấm thì `make up` là đủ |
| D4 | CP1 gồm postgres, minio, minio-init, qdrant, embedding, litellm và đều thuộc profile `core` | Chặng sau (pipeline, mcp-knowledge) đều cần LiteLLM `embed` |
| D5 | Secret sinh bằng `scripts/init-env.sh`: chỉ điền biến **đang trống**, không ghi đè, `chmod 600`. Khóa mô hình nằm riêng trong `.llm.env`, **chỉ** container litellm đọc (`env_file`) | Chạy lại không làm đổi mật khẩu (volume Postgres đã khởi tạo sẽ không khớp nếu đổi) |
| D6 | Virtual key LiteLLM có **giá trị xác định trước** trong `.env` (`LITELLM_KEY_*`) và được đăng ký bằng `/key/generate` nếu `/key/info` chưa thấy | Idempotent: `make up` lần 2 không tạo thêm key, service biết key từ đầu |
| D7 | `llm` trỏ tới `os.environ/LLM_MODEL` với `os.environ/LLM_API_KEY` | Giảng viên đổi nhà cung cấp/model chỉ bằng `.llm.env` (SUBMISSION yêu cầu) |
| D8 | Healthcheck Postgres dùng `pg_isready -h 127.0.0.1` (qua TCP) | Server tạm trong lúc chạy init chỉ nghe unix socket: nếu dùng socket, service báo healthy **trước khi** init xong |
| D9 | Qdrant và TEI không có curl, nên healthcheck dùng `bash /dev/tcp`; MinIO dùng `mc ready local` | Không phải thêm image hay sidecar |
| D10 | Bảng nguồn **không** có CHECK trần hạn mức theo phân khúc | CP3 phải chèn được dòng vượt trần để contract bắt; trần chỉ kiểm ở Silver |
| D11 | FK `ON DELETE CASCADE` từ đơn/yêu cầu về khách | Test xóa khách ở CP3 không bị FK chặn; Debezium phát sự kiện delete cho cả dòng con |
| D12 | `make up` không dùng `docker compose up --wait` mà tự chờ bằng `scripts/wait-healthy.sh` | Service một lần như `minio-init` và `register-cdc` thoát mã 0 làm `--wait` bị treo hoặc báo lỗi |
| D13 | LiteLLM `require_auth_for_metrics_endpoint: false` | Từ v1.11x, `/metrics` mặc định đòi Bearer key; Prometheus scrape không key. Cổng chỉ bind 127.0.0.1, metrics không chứa khóa |
| D14 | MinIO dùng `cgr.dev/chainguard/minio@sha256:f6ecf956…` (RELEASE.2026-12-14), ghim theo digest | `minio/minio` đã bị gỡ khỏi Docker Hub, quay.io trả 401. Image Chainguard có sẵn `sh` và `mc` nên healthcheck `mc ready local` và `minio-init` giữ nguyên |
| D15 | Postgres dùng `pgvector/pgvector:0.8.7-pg16` | Ghim cả bản pgvector lẫn bản Postgres, thay cho tag trôi `pg16` |
| D16 | TEI chạy với `--tokenization-workers 2 --max-batch-tokens 2048`, `mem_limit` 1536m | Mặc định TEI tạo một tokenizer worker mỗi CPU (12 worker, khoảng 3,3 GiB, bị OOM-kill ở 1 GiB). Với 2 worker thì đo được khoảng 920 MiB |

## 3. Mạng và cổng

| Mạng | Thuộc tính | Thành viên ở CP1 |
|---|---|---|
| `core-net` | thường (có Internet) | postgres, minio, minio-init, qdrant, litellm |
| `agents-net` | thường | litellm (agent-api, MCP sẽ vào sau) |
| `obs-net` | thường | litellm (Prometheus sẽ vào sau) |
| `models` | **internal** (không ra Internet) | embedding, litellm |
| `sandbox-net` | internal | (CP5) |

LiteLLM ở trên `core-net` để vừa vào được DB vừa ra Internet tới nhà cung cấp mô hình.

Cổng host, tất cả bind `127.0.0.1`:

| Cổng | Service | | Cổng | Service |
|---|---|---|---|---|
| 28101 | agent-api | | 28109 | langfuse-web |
| 28102 | airflow | | 28111 | research-agent |
| 28103 / 28104 | minio API / console | | 28112–28114 | mcp-data / knowledge / actions |
| 28105 | grafana | | 28115 | connect |
| 28106 | prometheus | | 28116 | pipeline |
| 28107 | qdrant | | 28108 | litellm |

Postgres và embedding **không** publish cổng ra host.

## 4. Postgres

DB và chủ sở hữu: `capstone` (postgres), `airflow` (airflow), `litellm` (litellm), `langfuse` (langfuse), `agent` (agent_state). Thu hồi `CONNECT` của PUBLIC trên mọi DB.

| Vai trò | Quyền |
|---|---|
| `cdc` | LOGIN REPLICATION; CONNECT capstone; SELECT 3 bảng nguồn |
| `ingest` | CONNECT capstone; SELECT/INSERT/UPDATE/DELETE `serving.*` |
| `agent_app` | CONNECT capstone; SELECT `crm.*`, `erp.*`, `serving.*`; **chỉ INSERT** `erp.credit_requests` (đủ cho `INSERT ... ON CONFLICT DO NOTHING`) |
| `airflow`, `litellm`, `langfuse`, `agent_state` | chủ DB riêng của mình, không vào được `capstone` |

Bảng: `crm.accounts`, `erp.orders`, `erp.credit_requests`, `serving.account_features`. Có trigger cập nhật `updated_at`. Publication `day28_publication` gồm 3 bảng nguồn. Script init chỉ chạy khi volume rỗng: khi đổi schema thì chạy `make clean` rồi `make up`.

## 5. Ngân sách RAM (mem_limit)

| Service | Giới hạn | | Ước tính toàn hệ (22 container, TEI) |
|---|---|---|---|
| postgres | 1 GiB | | CP1 thực dùng khoảng 2–2,5 GiB |
| minio | 768 MiB | | Toàn hệ khoảng 6,5–7,5 GiB (so với 9–10 GiB nếu dùng vLLM) |
| qdrant | 1 GiB | | Docker/WSL cấp 12 GiB |
| embedding (TEI) | 1,5 GiB (đo ~920 MiB) | | |
| litellm | 1,5 GiB | | |

## 6. Trình tự `make up`

1. `init-env`: tạo hoặc bổ sung `.env`; kiểm `.llm.env` có `LLM_MODEL` và `LLM_API_KEY`.
2. Kiểm `./models/...` đã có (nếu chưa thì báo chạy `make models`).
3. `docker compose up -d --build --remove-orphans` theo `PROFILES`.
4. `wait-healthy.sh`: chờ mọi service healthy (service một lần thì chờ exit 0), có timeout.
5. `bootstrap-litellm.sh`: đăng ký virtual key nếu chưa có.

Chạy lại trên hệ đang chạy: compose không tạo lại container nếu cấu hình không đổi, init-env không ghi đè, bootstrap bỏ qua key đã có.

## 7. Rủi ro và cách kiểm sớm

| Rủi ro | Cách xử lý |
|---|---|
| Tag image trong SERVICES.md hoặc tag TEI/MinIO không còn trên registry | `make pull` chạy ngay từ đầu; tag nào lỗi thì ghim bản gần nhất và ghi vào báo cáo |
| MinIO ngừng phát hành image community (từ cuối 2025) | Ghim một `RELEASE.*` cũ đã kéo được; nếu không được thì đổi sang SeaweedFS/Garage (S3-compatible) |
| LiteLLM chưa có giá của model đã chọn, nên spend = 0 | Thêm `model_info.input_cost_per_token/output_cost_per_token` vào `litellm/config.yaml` |
| Spend log ghi theo lô khoảng 1 phút | `verify` thử lại tối đa 120 giây |
| `prometheus` callback của LiteLLM không ra `litellm_*` | Kiểm phiên bản; scrape đúng `/metrics/` (có dấu `/` ở cuối) |
| CRLF làm hỏng script shell | `.gitattributes` ép LF; làm việc trong filesystem của WSL |

## 8. Kết quả chạy thật (2026-12-15)

Môi trường: Windows 11, WSL2 Ubuntu (kernel 6.18), Docker Desktop 29.9.2 tích hợp WSL; WSL cấp khoảng 7,6 GiB (chưa có `.wslconfig`); LLM `gemini/gemini-3.5-flash-lite` (Google AI Studio).
`make up PROFILES=core`: 5 service healthy, `minio-init` thoát mã 0. Chạy lại lần 2: không tạo lại container, không tạo thêm key.
`make verify`: **19 PASS / 0 FAIL**, bằng chứng ở `evidence/cp1-core.txt` (đã quét: không chứa giá trị bí mật nào).

### Lỗi thật đã gặp (dùng cho mục 9 của báo cáo)

| # | Triệu chứng | Nguyên nhân gốc | Cách sửa |
|---|---|---|---|
| 1 | `pull access denied for minio/minio` | MinIO ngừng phát hành image community, repo bị gỡ khỏi Docker Hub (quay.io cũng 401) | Đổi sang image Chainguard, ghim digest (D14) |
| 2 | `429 Too Many Requests` khi kéo từ Docker Hub | Giới hạn kéo ẩn danh của Docker Hub | Dùng image có sẵn hoặc từ ghcr/cgr; `docker login` cho các chặng sau |
| 3 | TEI: `unexpected argument '--served-model-name'` | TEI 1.8 không có cờ này (đó là cờ của vLLM) | Bỏ cờ; LiteLLM đã ánh xạ alias `embed` |
| 4 | TEI khởi động lại liên tục, log không báo lỗi | OOM-kill (exit 137): 12 tokenizer worker chiếm ~3,3 GiB > `mem_limit` 1 GiB | `--tokenization-workers 2` (D16) |
| 5 | `wait-healthy: lỗi: minio-init(exit=)` dù container thoát mã 0 | `read` với `IFS=$'\t'`: tab là ký tự khoảng trắng nên các trường rỗng liên tiếp bị gộp, cột lệch | Đổi dấu phân cách sang ký tự ống (pipe) |
| 6 | `/metrics/` trả 401 | LiteLLM v1.11x mặc định đòi xác thực cho metrics | `require_auth_for_metrics_endpoint: false` (D13) |
| 7 | (phòng ngừa) `LLM_MODEL=gemini-3.5-flash-lite` | LiteLLM cần tiền tố nhà cung cấp | `gemini/gemini-3.5-flash-lite` |
| 8 | Kiểm publication FAIL dù publication đúng | `string_agg(... ORDER BY 1)` sắp theo hằng số 1, không theo cột | Sắp theo biểu thức cột |
