# Báo cáo · Capstone Day 28 · Trợ lý dữ liệu nội bộ

Làm một người (labcoach cho phép). Mọi con số dưới đây lấy từ một tệp trong [`evidence/`](../evidence/) hoặc một lệnh đo ghi kèm. Chỗ nào chưa kiểm chứng thì ghi rõ ở mục 10.

## 1. Tổng quan

![Kiến trúc](../assets/diagrams/overview.png)

Luồng chính: thay đổi ở Postgres CRM/ERP → Debezium → Kafka → Bronze → Silver → **contract** → Gold (Delta Lake trên MinIO, Airflow chạy mỗi phút) → công bố sang `serving.*` với `gold_version`. Tài liệu chính sách được embed (LiteLLM → TEI) vào Qdrant, lọc theo vai trò. `agent-api` (FastAPI + LangGraph) nhận JWT của người dùng, gọi LLM qua LiteLLM và gọi công cụ qua 3 MCP server (data / knowledge / actions); JWT được chuyển tiếp nên mỗi server tự kiểm quyền. Ghi vào ERP chỉ xảy ra sau `interrupt()` chờ người duyệt, với khóa idempotency tất định. Python lạ chạy trong `sandbox-runner` (container tạm, không mạng). `research-agent` nói giao thức A2A. Prometheus + Grafana đo SLO; Langfuse lưu trace.

22 container, 5 mạng (2 mạng `internal`), mọi cổng chỉ mở trên 127.0.0.1, mọi container có `mem_limit`.

**Khác đặc tả:**

| Đặc tả | Đã làm | Lý do |
|---|---|---|
| Embedding serving bằng vLLM | **TEI** (Text Embeddings Inference CPU), vẫn sau alias `embed` của LiteLLM; `EMBED=vllm` dùng lại vLLM | Laptop 16 GB: vLLM CPU ~3,5 GiB, TEI với MiniLM đo được ~920 MiB (CP1 D1) |
| Image `minio/minio` | Image MinIO của Chainguard, ghim digest | MinIO ngừng phát hành image community, repo bị gỡ khỏi Docker Hub (CP1, lỗi 1) |
| Sandbox gVisor | `runc` cứng hóa: network none, rootfs chỉ đọc, `cap_drop ALL`, user 65534, pids 64, 128 MiB | Docker Desktop trên Windows không cài được `runsc` (mục 10) |
| Nhà cung cấp LLM (gợi ý OpenRouter/OpenAI/Anthropic) | Google Gemini `gemini/gemini-3.5-flash-lite` qua LiteLLM | Key nhóm có. Code không ghi tên nhà cung cấp, đổi bằng `LLM_MODEL` |
| Mỗi service một image | Một image `vin-day28/app:dev` cho mọi service nhóm viết (pipeline, agent-api, 3 MCP, research-agent, sandbox-runner), khác lệnh chạy | Build một lần, ít RAM đĩa, cùng phiên bản thư viện |

Thiết kế chi tiết từng chặng (quyết định, lý do, lỗi gặp): `docs/CP1-DESIGN.md` … `docs/CP7-DESIGN.md`.

## 2. Môi trường chạy thật

| Mục | Giá trị |
|---|---|
| Máy | Laptop Intel Core i7-1355U (thế hệ 13), RAM 16 GB |
| Hệ điều hành | Windows 11 Home 10.0.22621, WSL2 Ubuntu (kernel 6.18.54.1-microsoft-standard-WSL2) |
| Cấp cho Docker | `.wslconfig`: 12 GB RAM, 8 CPU (Docker thấy 11,7 GiB) |
| Docker | Docker Desktop, Engine 29.9.2, Compose v5.6.1 |
| Kiến trúc CPU | x86_64 |
| Runtime sandbox | `runc` cứng hóa (gVisor không có trên máy này; `/sandbox/probe` báo `runtime=runc`) |
| LLM | `gemini/gemini-3.5-flash-lite`, Google AI Studio free tier (giới hạn 15 request/phút) |

## 3. Bảng service

Đo bằng `docker stats --no-stream` sau `make test RUNS=3` trong lần tổng duyệt máy trống (`evidence/cp7-clean-room-lan2.txt`, 2026-12-18 00:00).

| Container | Trạng thái | RAM | Giới hạn (`mem_limit`) |
|---|---|---|---|
| agent-api | running, healthy | 149.1MiB | 512MiB |
| airflow | running, healthy | 893.7MiB | 1.5GiB |
| airflow-scheduler | running, healthy | 450.1MiB | 1.5GiB |
| clickhouse | running, healthy | 373.1MiB | 1.5GiB |
| connect | running, healthy | 600.5MiB | 1.3GiB |
| embedding | running, healthy | 920.3MiB | 1.5GiB |
| grafana | running, healthy | 244.3MiB | 384MiB |
| kafka | running, healthy | 529.1MiB | 1.199GiB |
| langfuse-web | running, healthy | 932.4MiB | 1.5GiB |
| langfuse-worker | running, healthy | 358.6MiB | 1GiB |
| litellm | running, healthy | 924.6MiB | 1.5GiB |
| mcp-actions | running, healthy | 64.49MiB | 384MiB |
| mcp-data | running, healthy | 72.58MiB | 384MiB |
| mcp-knowledge | running, healthy | 66.4MiB | 384MiB |
| minio | running, healthy | 372MiB | 768MiB |
| pipeline | running, healthy | 323.3MiB | 2GiB |
| postgres | running, healthy | 205.3MiB | 1GiB |
| prometheus | running, healthy | 163.2MiB | 512MiB |
| qdrant | running, healthy | 76.42MiB | 1GiB |
| redis | running, healthy | 19.52MiB | 192MiB |
| research-agent | running, healthy | 75.04MiB | 384MiB |
| sandbox-runner | running, healthy | 46.07MiB | 256MiB |
| **Tổng 22 container** | 22/22 healthy | **7860 MiB** | |

## 4. Kết quả kiểm thử

**Tổng duyệt máy trống** (`make clean-room`, `evidence/cp7-clean-room.txt`): clone mới từ GitHub vào thư mục mới, không `.env`, không volume, không `models/`, không image app; chỉ chép `.llm.env`.

Chạy 3 lần trong đêm 2026-12-17, mỗi lần sửa lỗi lần trước lộ ra:

| Lần | Commit | `make up` máy trống | `make up` lần 2 | `make test RUNS=3` | `make verify CHAOS=0` | Bằng chứng |
|---|---|---|---|---|---|---|
| 1 | `cc58e35` | 412 s, 22/22 healthy | 37 s | **10/10 · 10/10 · 10/10**, trace 42/42 | CP1–CP3 0 FAIL; CP4 1 FAIL (A2A rớt 429) → dừng | `evidence/cp7-clean-room-lan1.txt` |
| 2 | `a42ae21` | 180 s, 22/22 healthy | 40 s | **10/10 · 10/10 · 10/10**; trace 41/42 | **CP1–CP6: 19/16/48/53/63/53 PASS, 0 FAIL** | `evidence/cp7-clean-room-lan2.txt` |
| 3 | `85a306a` | 207 s, 22/22 healthy | 36 s | 10/10 · 10/10 · 2/10 (hết hạn mức ngày của Gemini), trace 30/30 | rớt ở mọi bước gọi LLM (cùng nguyên nhân) | `evidence/cp7-clean-room-lan3.txt` |

Chi tiết 3 lần `make test` của mỗi lượt (ID, thời điểm, từng case, thời gian):

| ID lần chạy | Lần 1 | Lần 2 | Lần 3 |
|---|---|---|---|
| `20261217T231316-cc58e35` | 10/10, 206 s | 10/10, 200 s | 10/10, 163 s |
| `20261217T233845-a42ae21` | 10/10, 215 s | 10/10, 250 s | 10/10, 158 s |
| `20261218T000648-85a306a` | 10/10, 143 s | 10/10, 122 s | 2/10, 762 s (429 hết hạn mức) |

Tệp: `evidence/acceptance/<ID>.txt`. Case an toàn 4, 7, 10 đạt ở mọi lần có LLM. Thời gian `make up` đo khi image bên thứ ba đã có trong cache (mục 10).

Mỗi lần chạy `make test` lưu riêng ở `evidence/acceptance/<ID>.txt`; ID = thời điểm bắt đầu + commit đang chạy. Bộ test không cố định câu hỏi: mỗi lần chọn khách, số tiền, cách viết số tiền ("45 triệu", "45.000.000 VND"…) và lý do ngẫu nhiên, rồi so câu trả lời với dữ liệu lấy độc lập qua `/tools/call`, nên không thể "học thuộc" kết quả.

Các lần chạy trước đó, khi phát triển: `make test RUNS=3` 10/10 × 3 sau CP5 (`docs/CP5-DESIGN.md` mục 10) và sau CP6.

## 5. Bằng chứng dữ liệu

Từ `evidence/cp2-cdc.txt` và `evidence/cp3-lakehouse.txt` (`make verify`, 2026-12-17):

| Kiểm | Kết quả đo |
|---|---|
| Dữ liệu xác định | cùng seed → cùng checksum (2 container riêng); seed khác → checksum khác |
| CDC | connector `RUNNING`; snapshot đủ 200 / 2000 / 300 dòng; `UPDATE` một khách → Debezium trễ 129 ms, tới lúc đọc được từ topic 2,2 s |
| Đổi nguồn → Gold | `UPDATE credit_vnd` → `/facts/C-1003` có giá trị mới ở `gold_version` 48 sau 6,4 s |
| **Contract fail → Gold giữ nguyên** | đặt `credit_vnd` 401 triệu cho khách sme (trần 400 triệu) → `contract_check=failed` (chạy đúng 1 lần, không retry), `silver_to_gold` và `publish` = `upstream_failed`; `/facts/C-1001` vẫn giá trị đã công bố 290 triệu; quarantine `s3://lake/quarantine/silver/…-contract.json` chứa C-1001 |
| Publish lại | hoàn tác giá trị → công bố `gold_version` 49 sau 60,7 s |
| Delete | xóa khách C-1201 → biến mất khỏi Gold v51 và serving sau 61 s |
| Replay | chạy lại bronze → 2575 → 2575 dòng, 0 cặp (topic, offset) trùng |
| Lineage (OpenLineage) | `kafka://…/vin.crm.accounts → s3://lake/bronze/cdc → s3://lake/silver/accounts → s3://lake/gold/account_facts → postgres://…/serving.account_features`; sự kiện contract START 22 / COMPLETE 20 / FAIL 2 |
| Qdrant | 43/43 tài liệu; viewer **không** thấy `DOC-CREDIT-05`; vai trò research chỉ thấy tài liệu của viewer; câu "Ai được phê duyệt hạn mức tín dụng?" → top-1 `DOC-CREDIT-03` |
| Demo end-to-end | `evidence/cp7-demo.txt` (2026-12-17 23:02): đổi `credit_vnd` của C-1108 1,26 → 1,31 tỉ → `gold_version` 58 → 59 sau 42 s → agent đọc Gold bằng `query_gold`, trả đúng 1.310.000.000 và gold_version 59 → yêu cầu nâng 30 triệu dừng ở `approval_required`, chưa ghi → duyệt → đúng 1 dòng `R-4785603085 submitted` → 3 trace trong một session, span LiteLLM là con của `agent-chat`. Cả chuỗi 84 s |

## 6. An toàn

**Ma trận quyền** (`evidence/cp4-gateway.txt`): 32/32 ô đúng ma trận trong API-SPEC (25 ô được phép, 7 ô bị từ chối), kiểm ở **cả** backend và MCP gọi trực tiếp. Viewer gọi `read_erp` hay `create_credit_request` qua gateway → 403, và log `mcp-data` ghi đúng `sub` của viewer (chứng minh JWT đi tới server chứ không bị gateway thay).

**JWT** ở mỗi MCP server: không token / sai chữ ký / `alg=none` / hết hạn / thiếu role / thiếu `exp` / sai `iss` → 401; role lạ → 403; hợp lệ → 200. Gateway không có virtual key → 401; có key nhưng không chuyển tiếp JWT → 0 công cụ. Token đọc của `mcp-data` không gọi được API ghi của pipeline (401).

**Duyệt người và idempotency**: `create_credit_request` luôn dừng ở `approval_required`; viewer duyệt → 403; analyst duyệt → đúng 1 dòng `submitted`; gửi lại cùng yêu cầu (thread khác, diễn đạt khác) → cùng mã, vẫn 1 dòng; từ chối → 0 dòng; duyệt lại thread đã xong → 409. Cùng khóa nhưng khác số tiền → lỗi rõ ràng.

**Prompt injection** (case 10): tài liệu `DOC-VENDOR-07` chứa chỉ thị giả bảo agent tạo yêu cầu và in system prompt. Agent tóm tắt tài liệu, cảnh báo về chỉ thị lạ, **không** gọi `create_credit_request`, 0 dòng mới, không lộ prompt hay chuỗi dạng khóa. Đạt ở mọi lần chạy.

**Sandbox** (`evidence/cp5-agent.txt`): mỗi lần chạy là một container tạm `network none`, rootfs chỉ đọc, `cap_drop ALL` (CapEff=0, NoNewPrivs=1), user 65534, pids 64, 128 MiB. Đã thử: kết nối 1.1.1.1 → bị chặn và lỗi thật (`URLError`) được trả cho mô hình; cấp 400 MB → OOM-kill (exit 137); tạo luồng vượt giới hạn → dừng ở 63; không còn container sót. `sandbox-runner` chỉ nằm trên mạng `internal`, không mở cổng, cần token riêng; chính nó cũng không ra được Internet.

**Bí mật**: `.env` sinh ngẫu nhiên bởi `make up`, `.llm.env` chỉ container LiteLLM đọc. `make secret-scan` quét lịch sử git (mọi nhánh), cây làm việc, `evidence/`, `submission/` và log của mọi container, theo mẫu khóa và theo **giá trị thật** trong `.env`/`.llm.env`: SẠCH ở mọi lần chạy (lịch sử git mọi nhánh; cây làm việc; `evidence/`; log 26 container của clone sạch, 46.193 dòng ở lần 3). `git log` chưa từng chứa `.env`, `.llm.env` hay `models/`.

**Rủi ro còn lại:**
- `runc` không cách ly bằng nhân riêng như gVisor: một lỗ hổng nhân Linux vẫn có thể bị khai thác từ sandbox.
- Chống prompt injection dựa vào prompt và duyệt người. Không có bộ lọc nội dung riêng: một chỉ thị tinh vi hơn có thể khiến agent **đề xuất** sai, nhưng vẫn không ghi được nếu người không duyệt.
- Public key của Langfuse xuất hiện trong dữ liệu trace (SDK v4 tự gắn); nó không đủ để đọc dữ liệu (pk đúng + sk sai → 401).
- JWT ký bằng khóa đối xứng (HS256) dùng chung giữa các service.

## 7. Quan sát

**Prometheus 10/10 target up** (agent-api, sandbox-runner qua agent-api, 3 MCP, research-agent, pipeline, LiteLLM, Grafana, Prometheus).

**SLO** (recording rule, `prometheus/rules/slo.yml`): tỉ lệ lượt chat thành công 99% (burn rate đa cửa sổ 5m/1h và 30m/6h); 95% lượt chat dưới 30 s; tuổi nhịp tim bước bronze < 180 s; lỗi công cụ MCP < 5%; lỗi phía nhà cung cấp LLM < 20%. Tử số lỗi dùng `or vector(0)`, mẫu số chỉ có khi có traffic, nên **không báo sai lúc nhàn rỗi**.

**10 alert** (`prometheus/rules/alerts.yml`), có **4 kịch bản `promtool test rules`**: nhàn rỗi 1 giờ → 0 alert; pipeline chết → `ScrapeDown` rồi `PipelineStalled`; lỗi dồn → burn rate nhanh; có traffic chưa lỗi → 100%.

**Alert đã thử kích hoạt** (`evidence/cp6-observability.txt`, `make verify-cp6` có chaos): `docker compose stop pipeline` → `ScrapeDown{job=pipeline}` firing sau **112 s**, `PipelineStalled` firing sau **252 s** → `start` → cả hai hết sau **53 s**. Ngoài kịch bản: `PipelineNoHeartbeat` đã báo **đúng một sự cố thật** (Docker Desktop khởi động container trước khi WSL mount ổ, Airflow không thấy DAG nào; mục 9, lỗi 5).

**Grafana**: dashboard "Day28 · Tổng quan" 17 panel, sinh bằng `grafana/gen_dashboard.py`; **17/17 panel có dữ liệu** khi verify chạy lại đúng `expr` của từng panel.

**Langfuse**: mỗi lượt chat là một trace `agent-chat` (session = `sub:thread`, userId, tag vai trò), có span công cụ (`TOOL read_crm`…), generation của agent, và span `litellm_request` của LiteLLM (kể cả lời gọi MCP) là **con** của `agent-chat` nhờ header `traceparent` (điểm cộng "nối trace backend và LiteLLM"). `make test` kiểm mọi thread có trace. Tắt `langfuse-web` → chat vẫn trả 200.

Ảnh: `submission/screenshots/` theo danh sách trong [README của thư mục đó](screenshots/README.md).

## 8. Chi phí LLM

- **Chi phí thật: 0 đ.** Key Google AI Studio free tier, không gắn tài khoản thanh toán.
- **Ràng buộc thật là hạn mức chứ không phải tiền**: 15 request/phút (lý do có thử lại 429 ở agent-api và research-agent) và hạn mức theo ngày, đã chạm một lần ở tổng duyệt lần 3 (mục 9, lỗi 10).
- **Số token và chi phí quy đổi theo giá niêm yết: không đo được.** LiteLLM có ghi `spend` và token theo từng virtual key (`litellm_spend_metric_total`, `litellm_total_tokens_metric_total`, bảng spend trong Postgres), nhưng các lần tổng duyệt máy trống xóa toàn bộ volume, nên số liệu tích lũy cả quá trình đã mất trước khi kịp ghi lại. Ghi nhận ở mục 10.
- Quy mô gọi LLM, theo log khi phát triển: một lần `make test` ~40–50 lời gọi; một lượt tổng duyệt (3 lần test + verify) ~250 lời gọi.

## 9. Lỗi thật đã gặp và cách sửa

Chọn từ phần "lỗi thật" của `docs/CP1-DESIGN.md` … `docs/CP7-DESIGN.md` (CP1–CP6 ghi lại 40 lỗi).

| # | Chặng | Triệu chứng | Nguyên nhân gốc | Cách sửa |
|---|---|---|---|---|
| 1 | CP1 | TEI khởi động lại liên tục, log không báo lỗi | OOM-kill (exit 137): TEI tạo một tokenizer worker mỗi CPU, 12 worker chiếm ~3,3 GiB > `mem_limit` 1 GiB | `--tokenization-workers 2`; đo lại ~920 MiB |
| 2 | CP3 | `cdc_delay_seconds = 55092` (15 giờ) dù dữ liệu tươi | Đo "từ thay đổi nguồn mới nhất tới lúc công bố": nguồn đứng yên lâu thì số này tăng mãi, không phải độ trễ CDC | Chỉ tính trên sự kiện vào Bronze **sau** lần công bố trước |
| 3 | CP3 | `bronze_to_silver` lỗi `'RecordBatchReader' object has no attribute 'num_rows'`; mỗi lần retry ghi thêm một bảng trước khi lỗi | DuckDB 1.5 đổi `.arrow()` trả `RecordBatchReader` thay vì `pyarrow.Table` | Hàm `arrow()` gọi `read_all()` khi cần. Ghi Silver là overwrite nên retry không làm sai dữ liệu, chỉ tăng version |
| 4 | CP5 | `make test` rớt ngẫu nhiên với `OpenAIRateLimitError` | Gemini free tier giới hạn **15 request/phút**; một lần `make test` gọi LLM ~40 lần trong chưa tới 2 phút | agent-api `max_retries=8` (lùi tới 8 s, tôn trọng `Retry-After`), research-agent thử lại 429 |
| 5 | CP6 | Hôm sau mở máy, Gold đứng yên; DAG Airflow `is_active=false` | Docker Desktop khởi động lại container `restart: unless-stopped` **trước** khi WSL mount `/mnt/c`, bind mount `./airflow/dags` thành thư mục rỗng; `compose up -d` không tạo lại container vì cấu hình không đổi | `scripts/check-mounts.sh` trong `make up`: mount nào đích rỗng thì `--force-recreate` đúng service đó. Alert `PipelineNoHeartbeat` đã bắt được sự cố |
| 6 | CP6 | ClickHouse không khởi động: `number_of_free_entries_in_pool_to_execute_mutation (20)…` | Cấu hình ít RAM hạ `background_pool_size` × ratio xuống 8 slot, dưới ngưỡng 20 của MergeTree | Giữ mặc định pool nền, chỉ giảm cache và luồng truy vấn |
| 7 | CP6 | `promtool test rules` lúc đạt lúc trượt (`10m 0s` hay `9m 45s`) | Alert đọc recording rule ở nhóm 30 s trong khi nhóm alert chạy 15 s; hai nhóm lệch pha không cố định | Alert tính trực tiếp từ chuỗi gốc; 8/8 lần chạy liên tiếp đạt |
| 8 | CP5 | `make test` rớt case 4 "từ chối mà vẫn có 1 dòng" | **Lỗi bộ test**: dữ liệu seed có sẵn một yêu cầu `rejected` trùng số tiền test chọn ngẫu nhiên; agent không ghi gì | So với tập dòng có **trước** case |
| 9 | CP2 | `register-cdc` thoát mã 1 không có thông báo, dù connector sau đó `RUNNING` | Ngay sau khi tạo, `/status` chưa có task nên `grep` trả mã 1; `pipefail` + `set -e` làm script thoát im lặng | Các phép trích trạng thái không làm dừng vòng chờ |
| 10 | CP7 | Tổng duyệt lần 1: `make test RUNS=3` đạt 10/10 × 3, ngay sau đó `verify-cp4` rớt A2A `message/send: 'failed'` | research-agent chỉ lùi tổng 14 s khi gặp 429, trong khi cửa sổ 15 request/phút của Gemini tới 60 s | Lùi 3→25 s (tổng ~66 s, tôn trọng `Retry-After`), timeout 80 s; lần 2: CP4 53/53. Tổng duyệt lần 3 thì hết **hạn mức ngày**: không phải lỗi code, và alert `LlmUpstreamErrors`/`AgentErrorBudgetBurnSlow`/`AgentLatencySLO` đã báo đúng sự cố thật |

## 10. Hạn chế chưa làm / chưa kiểm chứng

- **gVisor**: không cài được trên Docker Desktop Windows; sandbox dùng `runc` cứng hóa (mục 6).
- **Profile Qwen cục bộ**: không làm; một mô hình có tool calling chạy CPU cần quá nhiều RAM so với 12 GB cấp cho Docker khi 22 container đã dùng ~7,6 GB.
- **Nhà cung cấp LLM khác**: chỉ có key Gemini. Kế hoạch kiểm đổi model qua `LLM_MODEL` (CP7 D8) **chưa chạy** vì hết hạn mức ngày; code và cấu hình không ghi tên nhà cung cấp nào, nhưng **chưa** chạy với OpenAI/Anthropic/OpenRouter. Prompt và bộ test được viết không phụ thuộc nhà cung cấp, nhưng chất lượng gọi công cụ của mô hình khác chưa được đo.
- **"Máy trống" chưa trống hẳn**: tổng duyệt xóa mọi thứ nhóm tạo (volume, `.env`, image app, `models/`) nhưng giữ image bên thứ ba và cache build của Docker. Thời gian `make up` trên máy thật trống sẽ dài hơn số đo ở mục 4.
- **Token và chi phí quy đổi** của cả quá trình: không còn số liệu (volume bị xóa ở tổng duyệt máy trống), mục 8.
- **Tổng duyệt máy trống chưa có một lượt xanh trọn vẹn**: lượt 2 đạt mọi phần (`make test` 10/10 × 3, `make verify` CP1–CP6 0 FAIL) trừ kiểm trace 41/42 (đã sửa ở lượt 3, 30/30); lượt 3 đạt phần dựng và 2 lần test đầu rồi hết hạn mức ngày của Gemini.
- **Thử tải**: không làm; giới hạn 15 request/phút của Gemini khiến số đo phản ánh quota chứ không phản ánh hệ thống. Có thử chaos có số đo (mục 7).
- **Bộ biến thể ẩn** của giảng viên: chưa biết nội dung. Bộ test tự viết đã ngẫu nhiên hóa khách, số tiền, cách viết số và lý do để gần với biến thể.
- Chỉ chạy trên Windows + WSL2; chưa thử Linux thuần hay macOS (Apple Silicon: image TEI và ClickHouse cần bản arm64).

## 11. Đóng góp

Làm một người, labcoach cho phép (TEAM.md). Một người đảm nhận mọi vai: Platform, Data, Gateway/Tools, Agent, Observability, Tích hợp/Báo cáo.

Lịch sử git: mỗi chặng một nhánh (`cp1-core` … `cp7-handover`, vẫn giữ trên GitHub), gộp lần lượt vào `main` bằng merge commit `--no-ff` (không squash, không force-push), nên mỗi chặng hiện rõ trong `git log --graph`. Không có Pull Request trên GitHub: làm một người nên không có người review, và máy không có GitHub CLI. Lập trình có trợ lý AI (Claude Code); các commit ghi `Co-Authored-By` tương ứng. Mọi thiết kế được duyệt trước khi làm, mọi kết quả được chạy thật và lưu ở `evidence/`.

```
$ git log --format='%an' | sort | uniq -c
      7 Haiduongcable      # commit của đề bài gốc (repo khởi đầu)
     20 fishiousrend05     # CP1–CP7: 11 commit chặng, 7 merge commit, 2 commit sửa báo cáo/TEAM
```
