# CP6 · Quan sát: phân tích và thiết kế

Phần E của rubric (12 điểm) chấm 4 điều: **Prometheus 10/10 target up**; **SLO đúng, không báo sai khi nhàn rỗi**; **Grafana ≥ 12 panel có dữ liệu**; **Langfuse có trace với span công cụ**. PHASES thêm một bài tự kiểm: tắt `pipeline` thì alert `PipelineStalled`/`ScrapeDown` phải đổi trạng thái, bật lại thì hết. Phần F (demo) cần trace để kết thúc chuỗi "đổi CRM → Gold tăng version → hỏi → tạo yêu cầu → trace". Điểm cộng có mục "nối trace backend và LiteLLM bằng traceparent".

Nguyên tắc của CP6: **quan sát không được làm hỏng hệ thống được quan sát**. Langfuse chậm hay chết thì agent vẫn trả lời. Tắt profile `obs` thì CP1–CP5 vẫn chạy và vẫn verify được. Và **alert chỉ kêu khi thật sự có chuyện**: không có traffic thì không phải lỗi.

## 1. Phạm vi và tiêu chí đạt

| # | Tự kiểm (RUBRIC E + PHASES CP6) | Cơ chế bảo đảm |
|---|---|---|
| 1 | Prometheus 10/10 target up | Đúng 10 job, mỗi job 1 target (I3). Prometheus chỉ ở `obs-net` |
| 2 | SLO rule nạp, không báo sai khi nhàn rỗi | SLO dựa trên **tỉ lệ** (0/0 = không có dữ liệu = không kêu), độ tươi dựa trên **nhịp tim bước bronze** chứ không phải "từ lần publish cuối" (I5, I6). Chứng minh tất định bằng `promtool test rules` (kịch bản nhàn rỗi 1 giờ → 0 alert) + verify kiểm 0 alert firing trên hệ thật |
| 3 | Tắt pipeline → `ScrapeDown` + `PipelineStalled` đổi trạng thái, bật lại → hết | verify-cp6 tự `docker compose stop pipeline`, đợi alert firing, `start`, đợi resolved, ghi mốc thời gian (I14) |
| 4 | Grafana ≥ 12 panel có dữ liệu | Dashboard provision sẵn 17 panel. verify chạy lại **chính câu PromQL của từng panel** và đếm panel có dữ liệu (I9) |
| 5 | Langfuse trace `agent-chat` có span công cụ + trace LiteLLM | agent-api dùng Langfuse SDK + LangChain CallbackHandler (span cho từng tool, generation cho từng lời gọi LLM); LiteLLM bật callback Langfuse (I10, I11) |
| 6 | (cộng) nối trace backend và LiteLLM | Gửi `traceparent` W3C từ span của agent sang LiteLLM; không được thì dùng `existing_trace_id` trong metadata. Báo cáo ghi đúng cách nào chạy (I12) |

Bằng chứng: `make verify-cp6` → `evidence/cp6-observability.txt`. Ảnh Grafana và trace Langfuse cho `submission/` (che thông tin nhạy cảm) chụp ở CP7.

## 2. Service mới (profile `obs`): đủ 22 container

| Service | Image (SERVICES.md) | Cổng host | RAM (giới hạn) | Mạng | Ghi chú |
|---|---|---|---|---|---|
| prometheus | `prom/prometheus:v3.5.0` | 28106 | 512 MiB | obs-net | retention 2 ngày / 1 GB, `--web.enable-lifecycle` tắt |
| grafana | `grafana/grafana:12.1.1` | 28105 | 384 MiB | obs-net | datasource + dashboard provision từ repo, tắt anonymous, mật khẩu admin từ `.env` |
| clickhouse | `clickhouse/clickhouse-server:25.8.33.6-alpine` | không | 1,5 GiB | obs-net | cấu hình ít RAM (I8), user/mật khẩu từ `.env` |
| redis | `redis:7.2.11-alpine` | không | 192 MiB | obs-net | `requirepass`, `maxmemory 128mb`, `noeviction` (Langfuse yêu cầu) |
| langfuse-web | `langfuse/langfuse:3.227.1` | 28109 | 1,5 GiB | obs-net, core-net | chạy migration Postgres + ClickHouse lúc khởi động; tạo sẵn org/project/key (headless init) |
| langfuse-worker | `langfuse/langfuse-worker:3.227.1` | không | 1 GiB | obs-net, core-net | xử lý hàng đợi Redis → ClickHouse, đọc/ghi sự kiện ở MinIO bucket `langfuse` |

Sau CP6: 16 container dài hạn của CP1–CP5 + 6 = **22**. Giới hạn RAM thấp hơn gợi ý của SERVICES.md (3 / 1,5 / 3 GiB) vì máy chỉ có 11,7 GiB cho Docker. Hiện core+data+agents dùng 6,1 GiB; dự kiến obs thêm khoảng 2–2,5 GiB, tổng ~8,5 GiB. Đo thật và ghi vào báo cáo. Nếu bị OOM thì nâng giới hạn ClickHouse trước (TROUBLESHOOTING).

langfuse-web/worker cần `core-net` vì Postgres (DB `langfuse`, role `langfuse` đã có từ CP1) và MinIO (bucket `langfuse` đã có từ CP1) nằm ở đó. ClickHouse và Redis chỉ ở `obs-net`.

## 3. Luồng quan sát

```
Metrics:  agent-api, mcp-data, mcp-knowledge, mcp-actions, research-agent, pipeline, litellm (/metrics/),
          sandbox-runner (qua agent-api /internal/sandbox-metrics), grafana, prometheus
            └── Prometheus (scrape 15 s) ── rules: recording SLO + alert ── Grafana (dashboard "Day28 · Tổng quan")

Trace:    POST /chat ─► agent-api: trace "agent-chat"  (sessionId = <sub>:<thread>, userId = sub, tags [role])
                          ├─ generation  llm (mỗi lần mô hình chạy: token, độ trễ)
                          ├─ span tool   read_crm / query_gold / run_python / ask_research_agent ... (input, output)
                          └─ header traceparent ─► LiteLLM ─► Langfuse: generation phía gateway (chi phí, nhà cung cấp)
          research-agent gọi LiteLLM với metadata trace_name "research-agent"
          Langfuse: langfuse-web (API, UI 28109) ─► Redis (hàng đợi) ─► langfuse-worker ─► ClickHouse; sự kiện gốc ở MinIO
```

## 4. Quyết định thiết kế

| # | Quyết định | Lý do |
|---|---|---|
| I1 | Profile `obs` độc lập: agent-api và LiteLLM **không** `depends_on` Langfuse. Thiếu `LANGFUSE_*` hoặc Langfuse không trả lời thì tắt trace, không lỗi | `make up PROFILES=core,data,agents` vẫn phải chạy như CP5. Quan sát không được thành điểm chết |
| I2 | Bí mật mới sinh bằng `scripts/init-env.sh` (đã có cơ chế thêm khóa còn thiếu vào `.env` cũ): `LANGFUSE_PUBLIC_KEY` (`pk-lf-…`), `LANGFUSE_SECRET_KEY` (`sk-lf-…`), `LANGFUSE_NEXTAUTH_SECRET`, `LANGFUSE_SALT`, `LANGFUSE_ENCRYPTION_KEY` (64 hex), `LANGFUSE_ADMIN_PASSWORD`, `LANGFUSE_S3_SECRET`, `CLICKHOUSE_PASSWORD`, `REDIS_PASSWORD`, `GRAFANA_ADMIN_PASSWORD` | Không có giá trị mặc định nào trong repo. Bổ sung mẫu `sk-lf-` vào bước quét bí mật trước commit |
| I3 | **Đúng 10 job Prometheus**: `agent-api`, `sandbox-runner`, `mcp-data`, `mcp-knowledge`, `mcp-actions`, `research-agent`, `pipeline`, `litellm`, `grafana`, `prometheus` | Rubric chấm "10/10". Prometheus chỉ ở `obs-net` (không vào `core-net` hay `sandbox-net`), nên không scrape qdrant/minio (cần thêm mạng và khóa) |
| I4 | `sandbox-runner` chỉ ở `sandbox-net` (spec: chỉ runner). Prometheus scrape nó **qua agent-api** `GET /internal/sandbox-metrics`: agent-api lấy `/metrics` của runner và trả nguyên văn; runner lỗi thì trả 502, nên job `sandbox-runner` báo `up=0` đúng sự thật | Không phá cô lập của sandbox-net chỉ để lấy metrics. Hạn chế: agent-api chết thì job này cũng down (ghi vào báo cáo) |
| I5 | SLO tính bằng tỉ lệ có điều kiện traffic: lỗi / tổng trên cửa sổ; khi không có request thì biểu thức ra rỗng (0/0), alert **không** kêu | Đây là nguồn "báo sai lúc nhàn rỗi" phổ biến nhất (`rate == 0` bị hiểu là sập) |
| I6 | Độ tươi dữ liệu = **nhịp tim bước bronze**. Pipeline thêm gauge `day28_pipeline_step_last_success_seconds{step}` (ghi mỗi bước `ok`). DAG CDC chạy bronze **mỗi phút kể cả khi không có sự kiện**, nên lúc nhàn rỗi nhịp tim vẫn đều. `PipelineStalled`: `time() - max_over_time(…{step="bronze"}[15m]) > 180` trong 1 phút | TROUBLESHOOTING: đừng đo "từ lần publish cuối" (không có thay đổi CRM thì không publish, tức không phải lỗi). `max_over_time` giữ giá trị cuối khi pipeline mất scrape, nên alert vẫn tăng dần chứ không biến mất |
| I7 | Alert chỉ ở trạng thái Prometheus (pending/firing, xem qua `/api/v1/alerts` và panel Grafana), **không** dựng Alertmanager | Rubric và PHASES chấm "alert đổi trạng thái". Thêm Alertmanager là thêm container ngoài danh sách 22 |
| I8 | ClickHouse cấu hình ít RAM: `max_server_memory_usage_to_ram_ratio`, cache nhỏ, tắt các bảng log hệ thống không cần (`query_log`, `trace_log`, `metric_log`, `asynchronous_metric_log`…), 1 node (`CLICKHOUSE_CLUSTER_ENABLED=false`) | Bản mặc định ăn nhiều GiB và ghi log hệ thống liên tục. Máy 16 GB |
| I9 | Grafana provision từ repo: datasource Prometheus (uid cố định `prom`) + dashboard JSON (uid `day28-overview`, 16 panel, mục 6). Không có panel nào cần sửa tay trên UI | Dựng lại từ máy trống ra đúng như cũ. verify đọc dashboard qua API rồi chạy lại từng `expr` |
| I10 | agent-api: Langfuse Python SDK **v4** (`langfuse==4.15.2`, OpenTelemetry; đúng bản có sẵn trong image LiteLLM v1.111, thử trong container: `pip check` sạch với `langchain==1.7.0`) + `langfuse.langchain.CallbackHandler`. Trace mở bằng `start_as_current_observation(as_type="agent")` + `propagate_attributes(...)`. Mỗi `/chat` và `/chat/resume` là một trace tên **`agent-chat`** (resume gắn tag `resume`), `session_id=<sub>:<thread>` (khớp ACCEPTANCE), `user_id=sub`, tags `[role, status]`, input = tin nhắn, output = `{status, answer, tool_calls, denied_tools}`. Span tool và generation LLM do CallbackHandler tạo | Span công cụ có sẵn từ callback của LangChain, không phải tự bọc từng tool. SDK có hook `mask` để che chuỗi giống JWT/khóa trước khi gửi (I13) |
| I11 | LiteLLM: callback **`langfuse_otel`** (`callbacks: ["prometheus", "langfuse_otel"]`), key và host truyền vào container litellm (không qua `.llm.env`) | Đọc mã trong image: `LangfuseOtelLogger` kế thừa logger OpenTelemetry của LiteLLM, mà logger này lấy header `traceparent` làm span cha. Callback `langfuse` (kiểu cũ) chỉ hỗ trợ `existing_trace_id` |
| I12 | (cộng) Nối trace: agent-api gửi header `traceparent` của span `agent-chat` trong mỗi request tới LiteLLM, cả `/v1/chat/completions` (`default_headers` của ChatOpenAI tạo theo request) lẫn gateway `/mcp`. Kết quả đo được: **một** trace chứa span agent, span tool, và các span `litellm_request` do chính LiteLLM ghi (gồm lời gọi MCP `mcp_data-read_crm`) | Không cần phương án dự phòng `existing_trace_id` |
| I13 | Trace không chứa bí mật: JWT người dùng không bao giờ là input của tool (nằm trong `Ctx`). Khóa LiteLLM là `SecretStr` trong ChatOpenAI. verify lấy trace qua API rồi quét toàn bộ JSON với mọi giá trị trong `.env` + JWT đã dùng | Rubric trừ 15 điểm nếu lộ khóa, mà trace là chỗ dễ lộ nhất (input/output đầy đủ) |
| I14 | Bài thử alert nằm **trong** `verify-cp6` (mặc định bật, `CHAOS=0` để bỏ qua): stop pipeline → đợi `ScrapeDown{job="pipeline"}` firing (~1,5 phút) và `PipelineStalled` firing (~4–5 phút) → start → đợi cả hai resolved. Ghi mốc thời gian từng chuyển trạng thái | Đây là bằng chứng "alert đã thử kích hoạt" cho mục 7 của báo cáo. Mất khoảng 8 phút nên có cờ bỏ qua khi chạy `make verify` nhiều lần |
| I15 | `make test` thêm bước Langfuse (ACCEPTANCE "Bổ sung"): sau mỗi lần chạy, với các thread vừa tạo, gọi `GET /api/public/traces?sessionId=<sub>:<thread>` → phải có trace `agent-chat`; case 1 phải có span `read_crm`. Langfuse không bật thì in **SKIP** rõ ràng, không giả là đạt | Trace "theo sessionId" là yêu cầu của bộ test, không chỉ của CP6 |
| I16 | Prometheus scrape mọi job không cần khóa: các `/metrics` tự viết không chứa dữ liệu nhạy cảm, LiteLLM đã tắt `require_auth_for_metrics_endpoint` từ CP1 (D13). Cổng host chỉ bind 127.0.0.1 | Config Prometheus không thể đọc biến môi trường, nên tránh phải sinh file config có bí mật |

## 5. Prometheus: target, SLO, alert

**10 job** (mục I3), `scrape_interval: 15s`, `evaluation_interval: 15s`. LiteLLM dùng `metrics_path: /metrics/` (TROUBLESHOOTING: không có dấu `/` thì 307).

**SLO** (file `prometheus/rules/slo.yml`, có recording rule để Grafana và alert dùng chung):

| SLO | Mục tiêu | Chỉ số (SLI) | Ghi chú nhàn rỗi |
|---|---|---|---|
| Agent sẵn sàng | 99% lượt chat không lỗi | `1 - sum(rate(day28_agent_chats_total{outcome="error"}[w])) / sum(rate(day28_agent_chats_total[w]))` | 0/0 → rỗng → không kêu |
| Agent độ trễ | 95% lượt chat < 30 s | tỉ lệ bucket `le="30"` / tổng của `day28_agent_chat_seconds` | như trên |
| Dữ liệu tươi | nhịp tim bronze ≤ 3 phút; độ trễ CDC công bố ≤ 5 phút | `day28_pipeline_step_last_success_seconds{step="bronze"}`, `day28_pipeline_cdc_delay_seconds` | bronze chạy mỗi phút kể cả khi không có sự kiện |
| Công cụ MCP | 99% lời gọi không lỗi (bỏ qua `denied`: từ chối đúng quyền không phải lỗi) | `day28_mcp_tool_calls_total{outcome="error"}` / tổng | 0/0 → rỗng |

**Alert** (`prometheus/rules/alerts.yml`, 10 alert; unit test `prometheus/tests/rules_test.yml`):

| Alert | Điều kiện | for | Mức |
|---|---|---|---|
| `ScrapeDown` | `up == 0` | 1m | critical |
| `PipelineStalled` | nhịp tim bronze cũ hơn 180 s (I6) | 1m | critical |
| `PipelineNoHeartbeat` | không có chuỗi nhịp tim bronze nào trong 15 phút (pipeline chưa từng chạy, Airflow không lên) | 10m | critical |
| `CdcDelayHigh` | `day28_pipeline_cdc_delay_seconds > 300` **và** lần công bố còn mới (< 15 phút): giá trị của lần công bố cũ không được làm alert kêu mãi lúc nhàn rỗi | 5m | warning |
| `ContractViolation` | `increase(day28_pipeline_contract_violations_total[10m]) > 0` | 0m | warning (dữ liệu bị chặn công bố, cần người xem) |
| `AgentErrorBudgetBurnFast` | tỉ lệ lỗi chat 5m > 14,4 × 1% **và** 1h > 14,4 × 1% (multi-window burn rate) | 2m | critical |
| `AgentErrorBudgetBurnSlow` | 30m > 6 × 1% **và** 6h > 6 × 1% | 15m | warning |
| `AgentLatencySLO` | tỉ lệ chat ≤ 30 s trong 15m < 95% | 10m | warning |
| `McpToolErrors` | tỉ lệ lỗi công cụ MCP 15m > 5% | 10m | warning |
| `LlmUpstreamErrors` | LiteLLM báo lỗi nhà cung cấp (429/5xx) tăng liên tục 10m | 10m | warning (Gemini free tier 15 req/phút) |

Kiểm "không báo sai khi nhàn rỗi": sau khi khởi động và nghỉ, `ALERTS{alertstate="firing"}` phải rỗng. Kiểm "báo đúng": bài chaos ở I14.

## 6. Grafana: dashboard "Day28 · Tổng quan" (17 panel, sinh bằng `grafana/gen_dashboard.py`)

| # | Panel | PromQL chính |
|---|---|---|
| 1 | Target up (x/10) | `sum(up)` / `count(up)` |
| 2 | Alert đang firing | `count(ALERTS{alertstate="firing"}) or vector(0)` |
| 3 | Lượt chat theo kết quả | `sum by (outcome) (rate(day28_agent_chats_total[$__rate_interval]))` |
| 4 | Độ trễ chat p50 / p95 | `histogram_quantile(0.95, sum by (le) (rate(day28_agent_chat_seconds_bucket[5m])))` |
| 5 | SLO sẵn sàng agent (30 phút) | recording rule `slo:agent_availability:ratio_30m` |
| 6 | Công cụ agent theo tên và kết quả | `sum by (tool, outcome) (increase(day28_agent_tool_calls_total[1h]))` |
| 7 | Bị từ chối theo vai trò (lớp 1 agent-api + lớp 2 MCP) | `day28_agent_tool_denied_total`, `day28_mcp_tool_denied_total` |
| 8 | Độ trễ công cụ MCP p95 theo tool | `histogram_quantile(0.95, sum by (le, tool) (rate(day28_mcp_tool_seconds_bucket[5m])))` |
| 9 | Sandbox theo kết quả (ok/error/timeout/oom) | `sum by (outcome) (increase(day28_sandbox_runs_total[1h]))` |
| 10 | Request LiteLLM theo model và trạng thái | metric request của LiteLLM (tên đúng xác định khi đọc `/metrics/` thật) |
| 11 | Token và chi phí LLM | metric token/spend của LiteLLM |
| 12 | Bước pipeline theo kết quả | `sum by (step, outcome) (increase(day28_pipeline_steps_total[1h]))` |
| 13 | Nhịp tim bronze (giây từ lần cuối) | `time() - day28_pipeline_step_last_success_seconds{step="bronze"}` |
| 14 | Phiên bản Gold và độ trễ CDC | `day28_pipeline_gold_version`, `day28_pipeline_cdc_delay_seconds` |
| 15 | Contract vi phạm và quarantine | `day28_pipeline_contract_violations_total`, `day28_pipeline_quarantined_total` |
| 16 | A2A research-agent theo kết quả | `sum by (outcome) (increase(day28_a2a_tasks_total[1h]))` |

Bản thật có 17 panel (hàng đầu 6 ô stat: target up, alert firing, SLO, Gold version, tuổi nhịp tim, độ trễ CDC) để còn dư nếu vài panel lúc chấm chưa có dữ liệu (ví dụ chưa ai chạy sandbox). verify-cp6 tạo một ít traffic trước (1 lượt chat, 1 lần sandbox, 1 lời gọi bị từ chối) rồi mới đếm.

## 7. `make verify-cp6`

| Nhóm | Kiểm |
|---|---|
| Container | 6 service obs healthy; cổng chỉ 127.0.0.1; có `mem_limit`; ClickHouse và Redis không publish cổng; Redis không cho vào khi thiếu mật khẩu |
| Prometheus | `promtool check config` và `check rules` trong container; `/api/v1/targets`: **đúng 10 target, 10 up**; đủ tên rule/alert ở mục 5; lúc nhàn rỗi 0 alert firing |
| Grafana | đăng nhập admin bằng mật khẩu `.env` được, anonymous bị chặn; datasource `prom` health OK; dashboard `day28-overview` có ≥ 12 panel; chạy lại `expr` của từng panel qua Prometheus, **≥ 12 panel có dữ liệu** (in danh sách) |
| Langfuse | `/api/public/health` OK; key headless dùng được; sau 1 lượt chat thật: có trace `agent-chat` đúng `sessionId=<sub>:<thread>`, `userId`, có observation GENERATION và span tool `read_crm`; có generation từ LiteLLM (cùng trace nếu nối được, I12); JSON trace không chứa bí mật/JWT |
| Bền vững | stop `langfuse-web` → `/chat` vẫn 200 → start lại. `make up PROFILES=core,data,agents` không cần obs (đã chạy ở CP5) |
| Chaos (I14) | stop pipeline → `ScrapeDown` firing → `PipelineStalled` firing → start → cả hai resolved, in mốc thời gian |
| Bí mật, RAM | log 6 service obs + agent-api + litellm không chứa bí mật; ghi RAM từng container và tổng |

`make verify` (CP1 → CP6) chạy lại toàn bộ để chắc CP6 không làm hỏng chặng trước.

## 8. Cấu trúc thay đổi

```
compose.yaml                       6 service obs; env Langfuse cho litellm và agent-api
prometheus/prometheus.yml          10 job
prometheus/rules/slo.yml           recording rule SLO
prometheus/rules/alerts.yml        9 alert
grafana/provisioning/datasources/prometheus.yml
grafana/provisioning/dashboards/day28.yml
grafana/dashboards/day28-overview.json
clickhouse/low-memory.xml          (I8)
litellm/config.yaml                callback Langfuse
app/day28/agent/tracing.py         khởi tạo Langfuse tùy chọn, trace agent-chat, traceparent
app/day28/agent/api.py, graph.py   gắn callback + header; /internal/sandbox-metrics
app/day28/pipeline/metrics.py      gauge nhịp tim theo bước
scripts/init-env.sh, .env.example  bí mật mới (I2)
scripts/verify-cp6.sh, Makefile    verify-cp6 (+ CHAOS=0)
tests/acceptance/run.py            bước kiểm Langfuse (I15)
```

## 9. Rủi ro

| Rủi ro | Cách xử lý |
|---|---|
| RAM: Langfuse v3 + ClickHouse nặng, tổng có thể vượt 11,7 GiB | I8; giới hạn từng container; đo sau khi chạy `make test`; nếu thiếu thì nâng ClickHouse/langfuse-web và hạ ở chỗ khác, ghi số thật |
| Khởi động lần đầu chậm (migration ClickHouse + Postgres của Langfuse) | `start_period` dài cho langfuse-web; `wait-healthy` đã chờ tối đa 600 s |
| SDK Langfuse v3 và LangChain 1.7 lệch API, hoặc LiteLLM v1.111 không kèm SDK langfuse | Thử trong container trước khi viết (cách đã làm ở CP4/CP5); dự phòng: callback `langfuse_otel` cho LiteLLM, tự tạo span tool bằng SDK cho agent |
| Langfuse ghi bất đồng bộ (Redis → worker → ClickHouse): trace xuất hiện sau vài giây | verify và `make test` chờ có giới hạn (poll tối đa ~60 s) thay vì đọc ngay |
| Tên metric của LiteLLM khác giữa các bản | Đọc `/metrics/` thật của v1.111 rồi mới viết panel 10–11 và alert `LlmUpstreamErrors` |
| Alert báo sai lúc vừa khởi động (series chưa có) | Biểu thức có `max_over_time`/điều kiện traffic; verify đợi qua thời gian khởi động rồi mới kiểm "0 firing" |
| Bài chaos làm `make verify` dài thêm ~8 phút | Cờ `CHAOS=0`; chạy đủ một lần để có bằng chứng |
| Gemini 15 req/phút | verify-cp6 chỉ tạo 1–2 lượt chat; `make test` đã có thử lại 429 |

## 10. Kết quả chạy thật (2026-12-17)

| Kiểm | Kết quả | Bằng chứng |
|---|---|---|
| `make verify-cp6` (CHAOS=1) | **56 PASS, 0 FAIL** | `evidence/cp6-observability.txt` |
| Prometheus target | **10/10 up** | verify-cp6 |
| Grafana | **17/17 panel có dữ liệu**: chạy lại đúng `expr` của từng panel sau một đợt traffic khởi động | verify-cp6 |
| promtool | `check config` + `test rules` 4 kịch bản (nhàn rỗi 1 giờ không alert nào; pipeline chết; lỗi dồn; có traffic chưa lỗi) **SUCCESS**, 8/8 lần chạy liên tiếp | verify-cp6 |
| Nhàn rỗi | 0 alert firing; tuổi nhịp tim bronze ≤ 180 s | verify-cp6 |
| Chaos | stop pipeline → `ScrapeDown{job=pipeline}` firing sau **112 s**, `PipelineStalled` firing sau **252 s** → start → cả hai hết sau **53 s** | verify-cp6 |
| Langfuse | trace `agent-chat` theo session `sub:thread`, userId, output; span TOOL `read_crm`; generation của agent; span `litellm_request` của LiteLLM (kể cả MCP) là **con của agent-chat** nhờ header `traceparent` (điểm cộng) | verify-cp6 |
| Langfuse bảo mật | sai key → 401; pk đúng + sk sai → 401; JSON trace không chứa bí mật nào (trừ public key, đã giải thích ở lỗi 6) | verify-cp6 |
| Langfuse hỏng | stop `langfuse-web` → chat vẫn 200 → start lại | verify-cp6 |
| `make test RUNS=3` | 10/10 × 3; case an toàn 4/7/10 đạt mọi lần | chạy tay |
| `make test` + kiểm trace | 10/10; **14/14 thread có trace**; case 1 có span `read_crm`; log sạch | chạy tay sau sửa lỗi 9 |
| `make verify CHAOS=0` (CP1→CP6) | 19 / 16 / 48 / 53 / 63 / 53 PASS, **0 FAIL** | không vỡ checkpoint cũ |
| RAM | 22 container ~7,6 GB (clickhouse ~220 MiB, langfuse-web ~870, worker ~390, grafana ~170, prometheus ~130, redis ~16) | verify-cp6 |

### Lỗi thật đã gặp

| # | Triệu chứng | Nguyên nhân gốc | Cách sửa |
|---|---|---|---|
| 1 | `make up` dừng: `dependency clickhouse failed to start`, log `The value of 'number_of_free_entries_in_pool_to_execute_mutation' setting (20)…` | Cấu hình ít RAM hạ `background_pool_size=4` × `ratio 2` = 8 slot, nhỏ hơn ngưỡng 20 có sẵn của MergeTree, nên ClickHouse dừng ở sanity check lúc khởi động | Giữ mặc định của pool nền, chỉ giảm cache, luồng truy vấn và tắt bảng log hệ thống. Ghi chú ngay trong `clickhouse/low-memory.xml` |
| 2 | Hôm sau mở máy: `PipelineNoHeartbeat` **pending**, Gold đứng yên. Trong DB Airflow cả hai DAG có `is_active=false`, chỉ còn 1 run `queued` từ hôm trước | Docker Desktop tự khởi động lại các container `restart: unless-stopped` **trước** khi WSL mount `/mnt/c`, nên bind mount `./airflow/dags` thành thư mục rỗng. Scheduler không thấy file DAG nào nên đánh dấu DAG không còn hoạt động. `docker compose up -d` không tạo lại container vì cấu hình không đổi | `scripts/check-mounts.sh` (chạy trong `make up`): so mọi bind mount từ repo với nội dung trong container, đích rỗng thì `--force-recreate` đúng service đó. Lần này nó tìm ra đúng `airflow` và `airflow-scheduler`. Alert mới của CP6 bắt được lỗi này: đây là lần alert báo **đúng** một sự cố thật |
| 3 | Panel "SLO sẵn sàng agent" trống dù có traffic | Chưa có lượt chat lỗi nào, nên chuỗi `outcome="error"` chưa tồn tại và tử số rỗng làm cả tỉ lệ rỗng (thay vì 100%) | Tử số lỗi `(… or vector(0))`. Không có traffic thì mẫu số vẫn rỗng hoặc 0, nên vẫn không kêu lúc nhàn rỗi. Thêm kịch bản promtool "có traffic, chưa lỗi → 100%" |
| 4 | Bài chaos báo `PipelineStalled không firing trong 500 s` | **Lỗi script kiểm**: chuỗi nhịp tim có nhãn `job="pipeline"`, nên alert in ra là `PipelineStalled/pipeline`, còn script grep `PipelineStalled=firing`. Lịch sử `ALERTS` cho thấy alert thật sự pending lúc +3 phút, firing lúc +4 phút | Grep theo `PipelineStalled[^ ]*=firing`. Bài học: trước khi kết luận alert sai thì đọc lại lịch sử `ALERTS` trong Prometheus |
| 5 | Bước `promtool test rules` trong verify nhận chuỗi rỗng dù promtool in `SUCCESS` | Kết quả promtool kết thúc bằng một dòng trống, `tail -1` lấy đúng dòng trống đó | `grep -oE "SUCCESS\|FAILED"` |
| 6 | Quét bí mật trong JSON trace báo `LANGFUSE_PUBLIC_KEY` | SDK Langfuse v4 tự gắn public key vào `scope.attributes` của mọi span | Public key là định danh công khai của project: verify kiểm "pk đúng + sk sai → 401" để chứng minh một mình nó không đọc được gì, rồi chỉ loại riêng nó khỏi danh sách quét. Secret key và mọi bí mật khác vẫn phải vắng mặt |
| 7 | Thiết kế ghi SDK Langfuse v3, nhưng image LiteLLM kèm **v4.15.2** với API khác (`start_as_current_observation`, `propagate_attributes`; không còn `start_as_current_span`/`update_current_trace`) | Đặt giả định theo tài liệu cũ trước khi thử | Thử trong container trước khi viết (đúng quy trình CP4/CP5): ghim `langfuse==4.15.2` cho agent-api, cùng bản với LiteLLM, `pip check` sạch |
| 8 | `promtool test rules` lúc SUCCESS lúc FAILED với cùng tệp: mong `10m 0s`, có lần ra `9m 45s` | `PipelineStalled` đọc recording rule ở nhóm `day28-slo` (30s) trong khi nhóm alert chạy 15s. Hai nhóm lệch pha không cố định, nên giá trị alert đọc được có thể trễ một nhịp. Đây là lỗi thật của alert (số trong thông báo lệch tới 30s), không chỉ của bài test | Alert tính tuổi trực tiếp `time() - max_over_time(…[15m]) > 180`. Recording rule vẫn giữ cho dashboard. Chạy promtool 8 lần liên tiếp: 8/8 SUCCESS |
| 9 | `make test RUNS=3`: cả 3 lượt 10/10 nhưng script dừng với traceback `RemoteDisconnected` ở bước kiểm trace Langfuse, mất bảng tổng | langfuse-web (Next.js) đôi lúc đóng kết nối khi đang bận ghi trace. Bước kiểm không bắt lỗi mạng | Hàm `get` thử lại 4 lần, nghỉ tăng dần. Lỗi còn lại thì báo FAIL kèm lý do, bảng tổng vẫn in ra |
