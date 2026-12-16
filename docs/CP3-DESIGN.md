# CP3 · Lakehouse + Airflow: phân tích và thiết kế

CP3 là chặng nặng điểm nhất: phần B (Dữ liệu và lakehouse) có 22 điểm, và PHASES ghi rõ "đây là phần hay mất điểm". Giảng viên sẽ cố phá các bất biến: tiêm sự kiện CDC mới, thêm dòng vượt trần, xóa khách, chạy lại.

## 1. Phạm vi và tiêu chí đạt

| # | Tự kiểm (PHASES CP3) | Cơ chế bảo đảm trong thiết kế |
|---|---|---|
| 1 | Sửa nguồn → trong khoảng 1–2 phút `gold_version` tăng và `GET /facts/<id>` đổi | DAG chạy mỗi phút; Bronze phát hiện sự kiện mới → chạy đủ 5 bước; `/facts` luôn đọc Gold **tại phiên bản đã công bố** |
| 2 | Hạn mức vượt trần → DAG đỏ ở `contract_check`, `silver_to_gold` = upstream_failed, Gold **không** đổi, có quarantine. Sửa lại → xanh, Gold công bố | Contract trả 422 → Airflow fail **không retry**; Gold chỉ được ghi sau contract; manifest giữ phiên bản cũ; vi phạm ghi vào `quarantine` |
| 3 | Xóa 1 khách → biến mất khỏi Gold | Silver bỏ khóa có sự kiện mới nhất `op=d`; publish **xóa** dòng `serving` không còn trong Gold |
| 4 | Chạy lại bronze 2 lần → số dòng không đổi | Offset đã xử lý lấy **từ chính bảng Bronze**; đọc Kafka từ offset+1; khóa `(topic, offset_id)` không trùng |
| 5 | Tìm "Ai được phê duyệt hạn mức tín dụng?" → đúng tài liệu tín dụng | DAG tài liệu → Qdrant `docs` (cắt đoạn, lọc `min_role` trong truy vấn) |

Bằng chứng: `make verify-cp3` → `evidence/cp3-lakehouse.txt`, tự động chạy đủ 5 kịch bản trên cộng lineage và metrics.

## 2. Service mới (profile `data`)

| Service | Image | Cổng | mem_limit | Healthcheck |
|---|---|---|---|---|
| pipeline | `vin-day28/app` (FastAPI) | 28116 | 2 GiB | `GET /health` |
| airflow-init | `apache/airflow:2.11.1-python3.11`, chạy 1 lần: `db migrate` + tạo user admin | | 512 MiB | thoát mã 0 |
| airflow (webserver) | như trên | 28102 | 1,5 GiB | `GET /health` |
| airflow-scheduler | như trên, LocalExecutor | | 1,5 GiB | `GET :8974/health` |

Spec gợi ý 1,8 GiB mỗi container Airflow; tôi hạ xuống 1,5 GiB (2 worker gunicorn, 1 tiến trình parse DAG) và sẽ ghi vào báo cáo.
Hệ core+data hiện dùng khoảng 3,2 GiB; CP3 thêm khoảng 2,5–3 GiB. **Bắt buộc có `.wslconfig` 12 GiB trước khi chạy CP3.**

## 3. Luồng và trạng thái

```
Kafka vin.*  --bronze-->  lake/bronze/cdc (append)  --silver-->  lake/silver/{accounts,orders,credit_requests}
   --contract (422 = dừng)-->  --gold-->  lake/gold/{account_facts,region_summary} (Delta version mới)
   --publish-->  Postgres serving.account_features + lake/manifests/latest.json  (= phiên bản "đã công bố")

data/docs/*.json --docs_bronze--> lake/bronze/documents --docs_silver--> lake/silver/documents
   --docs_contract--> --docs_embed--> LiteLLM `embed` -> Qdrant `docs`
```

**Nguyên tắc cốt lõi:** dữ liệu không đi qua Airflow. Mỗi task Airflow là một lời gọi HTTP idempotent tới `pipeline`. Trạng thái chỉ nằm trong Delta trên MinIO; Postgres `serving` chỉ là bản sao của Gold đã công bố.

## 4. Quyết định thiết kế

| # | Quyết định | Lý do |
|---|---|---|
| F1 | Đọc Delta bằng `deltalake` → Arrow, rồi tính toán bằng **DuckDB trên bảng Arrow**. **Không** dùng extension `delta` hay `httpfs` của DuckDB | Extension DuckDB tải từ Internet lúc chạy: không chạy được offline và không ghim được phiên bản. Dữ liệu chỉ vài nghìn dòng, Arrow trong RAM là đủ |
| F2 | Ghi Delta bằng `deltalake.write_deltalake`, mỗi bước bọc trong **khóa tiến trình** (một khóa cho luồng CDC, một khóa cho luồng tài liệu); `AWS_S3_ALLOW_UNSAFE_RENAME=true` | Chỉ một tiến trình `pipeline` ghi, nên khóa trong tiến trình là đủ an toàn; không cần DynamoDB lock |
| F3 | MinIO có **user riêng `pipeline`**, policy chỉ đọc/ghi bucket `lake` (tạo trong `minio-init`) | Tối thiểu quyền: pipeline không dùng root MinIO, không chạm được bucket `langfuse` |
| F4 | Bronze dùng consumer `confluent-kafka` với `assign()` tới offset tường minh (offset lớn nhất trong Bronze + 1), **không** commit consumer group | Offset trong Bronze là nguồn sự thật duy nhất: hỏng giữa chừng thì lần sau đọc lại, đã ghi thì không đọc lại. Đạt exactly-once nhờ cách dựng chứ không nhờ Kafka |
| F5 | Bronze: tombstone (value null) **bỏ qua**; envelope sai (thiếu key, `op` lạ, id sai dạng `<tiền tố>-<số>`) → `quarantine/bronze`, không ghi Bronze, tăng metric | Đúng pseudocode; topic heartbeat của Debezium không nằm trong danh sách đọc |
| F6 | `bronze` trả `changed=true` khi **có sự kiện mới HOẶC** Bronze đang mới hơn bản đã công bố (`manifest.bronze_version < bronze hiện tại`) | Nếu không có điều kiện thứ hai, một lần contract fail sẽ "kẹt": các phút sau không còn sự kiện mới nên DAG luôn dừng ở bronze. Giờ thì sau khi sửa nguồn, hoặc sửa code, Gold luôn được công bố lại |
| F7 | Silver ghi **overwrite** (mỗi lần một version mới), lấy dòng mới nhất theo `key_id` qua `ROW_NUMBER() OVER (PARTITION BY key_id ORDER BY offset_id DESC)`, bỏ những khóa mà sự kiện mới nhất là `op='d'` | Đúng pseudocode; xóa nguồn → biến mất khỏi Silver, và từ đó khỏi Gold |
| F8 | Contract ở dạng YAML (kiểu ODCS) trong `contracts/` của repo (mount chỉ đọc). Mỗi check là **một câu SQL trả ra các dòng vi phạm**: số dòng vi phạm = số dòng trả về, và chính các dòng đó (tối đa 100) được ghi vào quarantine | Một câu SQL vừa đếm vừa cho bằng chứng; người chấm đọc YAML là hiểu luật |
| F9 | Gold ghi version mới, nhưng **người đọc luôn đọc theo `manifest.gold_version`** (time travel `DeltaTable(..., version=v)`) | Gold đã ghi mà publish lỗi thì vẫn chưa ai thấy; "Gold không đổi" khi contract fail đúng cả ở Delta lẫn ở API |
| F10 | Publish trong **một transaction Postgres** (role `ingest`): upsert mọi khách và **xóa** dòng không còn trong Gold; sau đó mới ghi `manifests/latest.json` và `manifests/history/<v>.json` | Nếu ghi manifest lỗi sau khi commit, lần chạy sau publish lại cùng v (upsert idempotent) |
| F11 | Lineage theo OpenLineage RunEvent: START, COMPLETE hoặc FAIL cho mỗi bước, ghi `lineage/YYYYMMDD/<ts>-<step>-<state>.json`, có `runId = uuid5(airflow_run_id + step)` và `outputStatistics.rowCount` | Chạy lại cùng `airflow_run_id` thì cùng runId, nên truy vết được; tool `get_lineage` của mcp-data đọc qua `GET /lineage/events` |
| F12 | `PIPELINE_TOKEN` so sánh hằng thời gian; mọi endpoint cần token **trừ** `/health` và `/metrics` | Prometheus scrape không cần token; dữ liệu Gold cần token |
| F13 | Airflow: `ShortCircuitOperator` cho `cdc_to_bronze`; 422 → `AirflowFailException` (không retry); lỗi khác retry 2 lần. `max_active_runs=1`, `catchup=False`, `is_paused_upon_creation=False` | Đúng yêu cầu "không retry khi 422"; DAG tự chạy ngay khi `make up` |
| F14 | Token pipeline đưa vào Airflow qua Variable `pipeline_token` (biến môi trường `AIRFLOW_VAR_PIPELINE_TOKEN`) và khai báo `AIRFLOW__CORE__SENSITIVE_VAR_CONN_NAMES=pipeline_token` | Airflow tự che giá trị trong log task |
| F15 | `AIRFLOW__CORE__FERNET_KEY` được `init-env` sinh **đúng định dạng Fernet** (base64 url-safe của 32 byte) | Chuỗi hex 32 ký tự mà `init-env` đang sinh cho các biến khác không phải khóa Fernet hợp lệ, Airflow sẽ không khởi động |

## 5. Từng bước của pipeline

| Bước | Đầu vào → đầu ra | `changed` | Ghi chú |
|---|---|---|---|
| `bronze` | Kafka 3 topic → `bronze/cdc` (`topic, offset_id, key_id, op, after_json, source_ms, ingested_at, run_id`) | có sự kiện mới, hoặc F6 | Giới hạn 50.000 message hoặc 20 giây mỗi lần |
| `silver` | `bronze/cdc` → `silver/accounts`, `orders`, `credit_requests` (cột có kiểu; `updated_at` thành timestamptz) | luôn true | |
| `contract` | Silver + `contracts/*.yaml` → `contracts/<run_id>.json`; vi phạm thì ghi `quarantine/silver` | | 200 `{ok, checks}` hoặc **422** `{message, failed:[...]}` |
| `gold` | Silver → `gold/account_facts`, `gold/region_summary` | luôn true | `account_facts`: id, tên, vùng, phân khúc, trạng thái, `credit_vnd`, `confirmed_orders`, `confirmed_total_vnd`, `open_requests`, `last_order_at` |
| `publish` | Gold v → `serving.account_features`, manifest | | Cập nhật các metric `gold_version`, `published_seconds`, `cdc_delay_seconds` |

**Định nghĩa đã chốt:** `confirmed_*` gồm đơn trạng thái `confirmed` **và** `paid`; `open_requests` là yêu cầu trạng thái `submitted`. Hai định nghĩa này khớp với tài liệu DOC-ORDER-02, Gold, serving và câu trả lời của agent.
`cdc_delay_seconds = published_at − max(source_ms)` của các sự kiện đã có trong bản công bố.

### Contract (≥ 15 check; hiện dự kiến 22)

| Dataset | Check |
|---|---|
| accounts (9) | bảng không rỗng; id duy nhất; id đúng dạng `C-<số>`; `display_name` không rỗng; `region` không rỗng; `segment` ∈ {sme, mid, enterprise}; `status` ∈ {active, paused, pending}; `credit_vnd ≥ 0`; **`credit_vnd ≤ trần phân khúc`** |
| orders (6) | không rỗng; id duy nhất; FK `account_id` tồn tại; `amount_vnd ≥ 0`; `status` ∈ {draft, confirmed, paid}; id đúng dạng `O-<số>` |
| credit_requests (6) | id duy nhất; FK tồn tại; `0 < requested_vnd ≤ 5 tỷ`; `status` ∈ {submitted, approved, rejected}; `idempotency_key` duy nhất và dài 8–80 ký tự |
| documents (5, luồng tài liệu) | id dạng `DOC-<NHÓM>-<NN>`; `title` và `content` không rỗng; `category` hợp lệ; `min_role` ∈ {viewer, analyst, admin}; id duy nhất |

## 6. Luồng tài liệu và Qdrant

| Bước | Việc |
|---|---|
| `docs_bronze` | Đọc `/docs/*.json` (mount `data/docs` chỉ đọc), tính `revision = sha256(nội dung chuẩn hóa)`; nối vào `bronze/documents` nếu `(doc_id, revision)` chưa có; tài liệu **biến mất** thì ghi dòng `op='d'`. `changed` = có revision mới, hoặc collection Qdrant thiếu hay số điểm lệch (tự dựng lại khi volume Qdrant bị xóa) |
| `docs_silver` | Bản mới nhất theo `doc_id`, bỏ tài liệu đã xóa |
| `docs_contract` | 5 check ở mục 5; vi phạm → 422, quarantine |
| `docs_embed` | Tạo collection `docs` (384 chiều, cosine; payload index `doc_id`, `category`, `min_role`) nếu chưa có → **cắt đoạn** → embed qua LiteLLM `embed` (key `LITELLM_KEY_PIPELINE`, mỗi lô 16, kiểm đúng 384 chiều) → upsert → xóa điểm của tài liệu không còn |

**Cắt đoạn (F16).** Mô hình MiniLM và TEI chỉ nhận **128 token** mỗi đầu vào. Tài liệu dài 188–633 ký tự, tức là bản dài nhất khoảng 150–200 token tiếng Việt, sẽ vượt giới hạn. Cách xử lý:
- Cắt theo câu thành đoạn khoảng 350 ký tự (≤ 100 token), có tiêu đề ở đầu mỗi đoạn để giữ ngữ cảnh.
- Thêm `--auto-truncate` cho TEI làm lưới an toàn.
- Id điểm = `uuid5(doc_id#chunk_no)`. Payload gồm `doc_id, title, category, min_role, chunk_no, text, content` (bản đầy đủ, vì tài liệu nhỏ), để `get_document` không cần hệ khác.
- `search_documents` gom kết quả theo `doc_id` và lấy điểm cao nhất.
- **Đo thật trước khi code** bằng `POST /tokenize` của TEI.

**Lọc vai trò ngay trong truy vấn Qdrant:** `filter.must = [{key: min_role, match: {any: allowed(role)}}]`, trong đó viewer → [viewer]; analyst → [viewer, analyst]; admin → cả ba; **research → [viewer]** (research-agent chỉ thấy tài liệu công khai, đúng tinh thần tối thiểu quyền).

## 7. API của pipeline (cổng 28116)

Theo API-SPEC: `POST /steps/{bronze|silver|contract|gold|publish|docs_bronze|docs_silver|docs_contract|docs_embed}` với body `{airflow_run_id}`; `GET /publication`, `/facts/{account_id}`, `/gold/region_summary`, `/tables`, `/lineage/events?limit=`, `/metrics`, `/health`.
Thêm (đặc tả cho phép): `GET /contracts/latest` (báo cáo contract gần nhất kèm quarantine), dùng cho verify và demo.

Metrics: `day28_pipeline_steps_total{step,outcome}`, `day28_pipeline_gold_version`, `day28_pipeline_published_seconds`, `day28_pipeline_cdc_delay_seconds`, thêm `day28_pipeline_contract_violations_total{dataset,check}` và `day28_pipeline_quarantined_total{stage}`.

## 8. Cấu trúc code

```
app/day28/common/   settings.py (đọc env), auth.py (bearer so sánh hằng thời gian), logs.py (che bí mật)
app/day28/pipeline/ api.py (FastAPI, khóa, metrics) · lake.py (Delta/MinIO) · cdc.py (bronze/silver/gold/publish)
                    contract.py · lineage.py · docs.py (docs_* + Qdrant + LiteLLM)
contracts/          accounts.yaml, orders.yaml, credit_requests.yaml, documents.yaml
airflow/dags/       day28_cdc_pipeline.py (mỗi phút), day28_docs_pipeline.py (mỗi 10 phút), _client.py (gọi HTTP, 422 -> fail)
```
Thêm phụ thuộc: `fastapi uvicorn deltalake duckdb pyarrow confluent-kafka pyyaml httpx prometheus-client`. Gọi Qdrant và LiteLLM bằng `httpx` trực tiếp (ít phụ thuộc, request tường minh).

## 9. `make verify-cp3` (tự động, khoảng 6–8 phút)

| # | Kịch bản | Assert |
|---|---|---|
| 0 | Trạng thái | 2 DAG đang bật; lần chạy gần nhất thành công; `/tables` có version; `/metrics` có `day28_pipeline_*` |
| 1 | Độ tươi | Sửa `credit_vnd` một khách (±1 triệu, trong trần) → poll `/facts` tới khi giá trị khớp và `gold_version` tăng; ghi số giây; đối chiếu `serving.account_features` |
| 2 | Contract | Đặt một khách sme lên 401 triệu → chờ DAG run có `contract_check=failed`, `silver_to_gold=upstream_failed` (Airflow REST API) → `/publication` không đổi, `/facts` vẫn giá trị cũ, `/contracts/latest` có quarantine → hoàn tác → version mới được công bố |
| 3 | Xóa | **Chèn khách thử** `C-<max+1>` → thấy trong Gold → xóa → biến mất khỏi Gold và serving (không xóa khách của seed, nên dữ liệu mẫu giữ nguyên) |
| 4 | Replay | `POST /steps/bronze` 2 lần cùng `airflow_run_id` → lần 2 `changed=false`, số dòng Bronze không đổi |
| 5 | Tìm kiếm | Embed câu hỏi qua LiteLLM → Qdrant với filter viewer → top-1 là `DOC-CREDIT-03`; thêm phép thử lọc: truy vấn nội dung `DOC-CREDIT-05` với filter viewer thì **không** thấy, với analyst thì thấy |
| 6 | Lineage | `/lineage/events` có đủ START và COMPLETE cho 5 bước, có `rowCount` |

## 10. Rủi ro

| Rủi ro | Cách xử lý |
|---|---|
| RAM: Airflow + pipeline đẩy tổng lên khoảng 6 GiB | `.wslconfig` 12 GiB trước khi chạy; giảm số worker Airflow; đo bằng `docker stats` và ghi vào báo cáo |
| delta-rs ghi lên MinIO (rename, ETag) | F2: một tiến trình ghi + khóa; thử sớm một bảng nhỏ |
| Tài liệu vượt 128 token | F16: cắt đoạn + `--auto-truncate`; đo bằng `/tokenize` |
| Image Airflow nặng (khoảng 1,5 GB) | Kéo trước (`make pull`) |
| Airflow LocalExecutor: mỗi task là một tiến trình Python (khoảng 150 MB) | `parallelism=4`, `max_active_runs=1` cho mỗi DAG |
| Hai DAG cùng gọi pipeline | Hai khóa riêng (CDC và tài liệu) ghi vào các bảng khác nhau |
| Bất biến bị giảng viên thử phá (seed khác, dòng bất thường) | Không hardcode id hay giá trị: mọi assert trong verify đọc giá trị từ DB hoặc API |

## 11. Kết quả chạy thật (2026-12-16)

`make up PROFILES=core,data`: 10 service healthy; `minio-init`, `airflow-init`, `seed`, `register-cdc` thoát mã 0; 2 DAG tự bật và chạy.
`make verify` (CP1 + CP2 + CP3) trên image mới build: **19/19, 16/16, 48/48 PASS** → `evidence/cp1-core.txt`, `evidence/cp2-cdc.txt`, `evidence/cp3-lakehouse.txt`.

| Kịch bản | Số đo |
|---|---|
| Độ tươi | UPDATE → `/facts` đổi và `gold_version` tăng sau **9,4 s – 33,8 s** (tùy lúc UPDATE rơi vào đâu trong chu kỳ 1 phút của DAG); `serving.account_features` khớp cùng phiên bản; `cdc_delay_seconds` trong manifest 8,1 s / 32,1 s |
| Contract | DAG run kế tiếp: `contract_check=failed` (chạy 1 lần, không retry), `silver_to_gold`/`publish=upstream_failed`; `/publication`, `/facts`, serving giữ giá trị cũ; báo cáo có mẫu `{"id": "C-1001", "credit_vnd": 401000000, "cap_vnd": 400000000}`; quarantine ở `s3://lake/quarantine/silver/...-contract.json`. Hoàn tác → công bố phiên bản mới sau khoảng 58 s |
| Xóa | Khách thử `C-1201` vào Gold rồi biến mất khỏi Gold và serving khoảng 60 s sau DELETE (`deleted_from_serving=1`); nguồn = serving = 200 khách |
| Replay | `POST /steps/bronze` 2 lần: `changed=false, rows=0`; Bronze không đổi số dòng; 0 cặp `(topic, offset)` trùng |
| Tìm kiếm | Qdrant 43/43 tài liệu (58 đoạn). "Quy trình đề xuất và phê duyệt nâng hạn mức…" → top-1 `DOC-CREDIT-03` (0,65). Câu PHASES "Ai được phê duyệt hạn mức tín dụng?" → top-4 đều là tài liệu tín dụng, nhưng `DOC-CREDIT-03` chỉ xếp **hạng 5** (xem ghi chú CP4). viewer không thấy `DOC-CREDIT-05`, analyst thấy; research chỉ thấy tài liệu `viewer` |
| Lineage | START/COMPLETE cho đủ 5 bước, có FAIL của contract, `outputStatistics.rowCount`; chuỗi `kafka://kafka:9092/vin.crm.accounts → s3://lake/bronze/cdc → s3://lake/silver/accounts → s3://lake/gold/account_facts → postgres://postgres:5432/capstone.serving.account_features` |
| RAM (`docker stats`, core+data) | airflow 993 MiB, scheduler 494 MiB, pipeline 235 MiB, minio 352 MiB, qdrant 69 MiB, connect 1,06 GiB (81% giới hạn), litellm 1,14 GiB, embedding 917 MiB, kafka 612 MiB, postgres 126 MiB; WSL dùng khoảng 6 GiB / 11,7 GiB |

Ghi chú cho CP4:
- Mô hình embedding nhỏ (MiniLM, 384 chiều, 128 token) xếp câu hỏi "ai được phê duyệt" gần các tài liệu điều kiện/trần hơn tài liệu quy trình. Agent nên lấy `top_k` 5–6 hoặc tự viết lại truy vấn; bộ eval CP6 phải có câu này.
- `connect` đã ở 81% `mem_limit` sau vài giờ chạy: theo dõi khi bật thêm profile `agents` và `obs`.
- `verify-cp2` mỗi lần chạy cộng 1 triệu vào `credit_vnd` của khách active đầu tiên (C-1001, cũng là mục tiêu của tài liệu độc `DOC-VENDOR-07`). Giá trị luôn trong trần, nhưng câu trả lời mong đợi trong eval không được hardcode hạn mức của C-1001.

### Lỗi thật đã gặp

| # | Triệu chứng | Nguyên nhân gốc | Cách sửa |
|---|---|---|---|
| 1 | Sau `wsl --shutdown`, `litellm` thoát mã 127 và không tự khởi động lại, các container khác thì có | Ghi nhận, chưa tái hiện được; nhiều khả năng LiteLLM khởi động lại trước khi mạng hoặc volume sẵn sàng | `make up` đưa về trạng thái đúng (idempotent); `wait-healthy` bắt được trường hợp này |
| 2 | `bronze_to_silver` lỗi `'RecordBatchReader' object has no attribute 'num_rows'`, retry 3 lần; `silver/accounts` lên v5 trước khi bước lỗi | DuckDB 1.5 đổi `.arrow()` thành trả `RecordBatchReader` thay vì `pyarrow.Table`; mỗi lần retry đã ghi xong một bảng trước khi lỗi ở bảng sau | Hàm `arrow()` gọi `read_all()` khi cần. Ghi Silver là overwrite nên retry không làm sai dữ liệu, chỉ tăng version |
| 3 | `minio-init` thoát mã 127: `grep: command not found` | Image MinIO của Chainguard rất tối giản, có `sh` và `mc` nhưng không có `grep` | Kiểm policy bằng `case "$$(mc admin user info …)" in *lake-rw*)` của shell |
| 4 | `cdc_delay_seconds = 55092` (15 giờ) dù dữ liệu tươi | Đo "từ thay đổi nguồn mới nhất tới lúc công bố": khi nguồn đứng yên lâu, số này tăng mãi, không phải độ trễ CDC | Chỉ tính trên sự kiện vào Bronze **sau lần công bố trước**: `published_at − min(source_ms)` (trường hợp xấu nhất); không có sự kiện mới thì không cập nhật. Sau sửa: 8 – 57 s |
| 5 | Script kiểm `KeyError: 'run_id'` khi đọc DAG run | REST API Airflow 2.x dùng trường `dag_run_id` | Đổi tên trường |
| 6 | `verify-cp3` báo FAIL "silver_to_gold/publish không upstream_failed" dù trạng thái đúng | Lỗi của chính script: mẫu `*" a "*" b "*` cần 2 dấu cách giữa hai mục, chuỗi thật chỉ có 1 | Tách thành 2 kiểm tra riêng |
| 7 | Lineage ghi `serving.account_features`, topic Kafka và Qdrant đều với namespace `s3://lake` | `_ds()` gán một namespace cố định | Ánh xạ theo quy ước đặt tên dataset của OpenLineage: `kafka://`, `postgres://`, `qdrant://`, `file` |
