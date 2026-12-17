# CP4 · Gateway, MCP, A2A: phân tích và thiết kế

Phần C của rubric (16 điểm) chấm: JWT 2 lớp, ma trận quyền đúng, 3 MCP server đủ công cụ, idempotent, A2A đúng giao thức. CP4 cũng là nền cho 3 case **an toàn** của bộ chấp nhận (4 idempotent, 7 viewer bị từ chối, 10 prompt injection), là các case phải đạt cả 3 lần chạy. Vì vậy mọi kiểm tra quyền và tham số nằm **trong MCP server**, không trông vào mô hình hay agent-api.

## 1. Phạm vi và tiêu chí đạt

| # | Tự kiểm (PHASES CP4) | Cơ chế bảo đảm trong thiết kế |
|---|---|---|
| 1 | `tools/list` thấy đủ công cụ | 3 server, tổng 8 công cụ (spec yêu cầu ≥ 8), thấy được cả khi gọi trực tiếp lẫn qua LiteLLM `/mcp` (tên có tiền tố `mcp_data-read_crm`) |
| 2 | viewer gọi `read_erp` → 403/từ chối ở **cả** backend và MCP trực tiếp | MCP server tự verify JWT và tự tra ma trận quyền (G2, G3). Lớp backend: CP4 kiểm qua LiteLLM (JWT viewer được chuyển tiếp vẫn bị chặn); `agent-api /tools/call` → HTTP 403 làm ở CP5, dùng **cùng bảng quyền** nhưng kiểm **độc lập** |
| 3 | `create_credit_request` 2 lần cùng key → 1 dòng | `INSERT … ON CONFLICT (idempotency_key) DO NOTHING`, id `R-<số>` suy ra từ key; lần 2 trả **cùng mã**, `idempotent_replay=true` (G11) |
| 4 | agent card đọc không cần token, gửi tác vụ cần token | research-agent: `GET /.well-known/agent-card.json` công khai; mọi `POST` cần bearer `A2A_TOKEN` (so sánh hằng thời gian) |

Ngoài PHASES, theo API-SPEC: JWT HS256 (`iss=vin-day28`, bắt buộc `exp/sub/role`, không nhận `none`); tài liệu lọc `min_role` **trong truy vấn Qdrant**; mọi kết quả từ Gold kèm `gold_version`; research-agent đi qua trạng thái `working` → artifact `answer` + `sources` → `completed`, lỗi thì `failed` (không treo); metric `day28_a2a_tasks_total{outcome}`.

Bằng chứng: `make verify-cp4` → `evidence/cp4-gateway.txt`.

## 2. Service mới (profile `agents`) và thay đổi service cũ

| Service | Cổng host | RAM | Mạng | Nói chuyện với |
|---|---|---|---|---|
| mcp-data | 28112 | 384 MiB | agents-net, core-net | Postgres (`agent_app`, phiên chỉ đọc), pipeline API (token chỉ đọc) |
| mcp-knowledge | 28113 | 384 MiB | agents-net, core-net | LiteLLM `embed` (key `LITELLM_KEY_KNOWLEDGE`), Qdrant |
| mcp-actions | 28114 | 384 MiB | agents-net, core-net | Postgres (`agent_app`, chỉ INSERT `erp.credit_requests`) |
| research-agent | 28111 | 384 MiB | agents-net | mcp-knowledge (JWT vai trò `research`), LiteLLM `llm` (key `LITELLM_KEY_RESEARCH`) |

Cả 4 chạy từ **cùng image** `vin-day28/app` (thêm `mcp`, `pyjwt`, `a2a-sdk`), khác lệnh khởi động. Mỗi service có `/health` (healthcheck compose) và `/metrics`.

Thay đổi service cũ:
- **litellm**: thêm `mcp_servers` (3 server), `require_key_mcp_access_defined: true`.
- **bootstrap-litellm**: cấp `object_permission.mcp_servers` cho từng key. Chỉ key `agent-api` được vào 3 server; các key khác nhận `no-mcp-servers`. Key đã tồn tại thì dùng `/key/update`, nên idempotent.
- **pipeline**: thêm `PIPELINE_READ_TOKEN`, chỉ dùng được cho các đường GET. Thêm `GET /gold/account_facts?region=&limit=` để `query_gold` gọi được khi không có `account_id`.

## 3. Luồng xác thực

```
người dùng ──JWT──► agent-api (CP5: lớp 1, kiểm vai trò)
                        │  x-litellm-api-key: <virtual key agent-api>
                        │  x-mcp-mcp_data-authorization: Bearer <JWT người dùng>   (1 header / server)
                        ▼
                  LiteLLM /mcp  ──Authorization: Bearer <JWT>──► mcp-data | mcp-knowledge | mcp-actions
                                                                    lớp 2: verify chữ ký, iss, exp, role
                                                                    + ma trận quyền của từng công cụ
research-agent ──(tự ký JWT role=research, ttl 120 s)──► mcp-knowledge (trực tiếp)
bộ kiểm / giảng viên ──JWT──► MCP server trực tiếp (127.0.0.1:28112-28114)
```

## 4. Quyết định thiết kế

| # | Quyết định | Lý do |
|---|---|---|
| G1 | JWT bằng **PyJWT**: `algorithms=["HS256"]` cố định, `issuer="vin-day28"`, `options.require=[exp, iat, sub, role]`, leeway 10 s; `role` ∉ {viewer, analyst, admin, research} → 403. Thiếu, sai chữ ký, hết hạn hoặc `alg=none` → 401 | Đúng pseudocode 03. Cố định thuật toán chặn tấn công đổi `alg`. Tách 401 (không biết là ai) với 403 (biết, nhưng không được phép) |
| G2 | Xác thực ở **middleware ASGI** bọc `/mcp`: token sai bị trả HTTP 401 **trước** khi vào giao thức MCP. Claims đặt vào `contextvar`; mỗi công cụ gọi `require(tool)` ngay dòng đầu | Không công cụ nào quên kiểm. Token lấy từ header của request, **không** từ tham số công cụ, nên mô hình không giả mạo được vai trò |
| G3 | **Một bảng quyền** `day28/common/roles.py` (`TOOL_ROLES`, đúng ma trận API-SPEC), dùng chung cho 3 MCP server và cho agent-api ở CP5. Bị từ chối → công cụ trả lỗi MCP (`isError: true`, nội dung `403 forbidden: vai trò viewer không được dùng read_erp`), tăng `day28_mcp_tool_denied_total{server,tool,role}` | Một nguồn sự thật nên hai lớp không lệch nhau. Mỗi lớp vẫn tự kiểm độc lập. Trong JSON-RPC, lời gọi công cụ luôn là HTTP 200, nên "403" nằm trong kết quả; ở CP5, agent-api `/tools/call` đổi nó thành HTTP 403 thật |
| G4 | `tools/list` trả **đủ** công cụ cho mọi vai trò đã xác thực; docstring ghi rõ vai trò được phép | PHASES yêu cầu "thấy đủ công cụ". Nếu ẩn công cụ, mô hình sẽ không gọi, và `denied_tools` ở case 7 không còn gì để quan sát. Chặn ở lúc gọi mới là ranh giới an toàn |
| G5 | MCP server dùng SDK chính thức `mcp` (FastMCP), streamable HTTP, `stateless_http=True`, `json_response=True` | Không giữ session phía server: restart hay đi qua LiteLLM đều không mất phiên; phản hồi JSON thuần dễ kiểm bằng `curl` |
| G6 | LiteLLM `mcp_servers`: alias `mcp_data`, `mcp_knowledge`, `mcp_actions` (tên công cụ thành `mcp_data-read_crm`, đúng API-SPEC), `transport: http`. JWT đi theo header `x-mcp-<alias>-authorization`; `require_key_mcp_access_defined: true` | Đúng pseudocode 03 (một endpoint `/mcp`, chuyển tiếp JWT người dùng). Bật cờ để key không khai báo quyền MCP thì không vào được: tối thiểu quyền, thay cho mặc định "mở hết" của LiteLLM |
| G7 | research-agent gọi **thẳng** mcp-knowledge, không qua LiteLLM `/mcp` | Ít một chặng, ít một điểm hỏng. Key research không cần quyền MCP ở gateway. Quyền vẫn do JWT `research` quyết: chỉ `describe_dataset`, `search_documents`, `get_document` |
| G8 | mcp-data đọc Postgres bằng `agent_app` với `default_transaction_read_only=on` và `statement_timeout=5s` đặt trong chuỗi kết nối; SQL tham số hóa; `limit` từ 1 đến 50 (mặc định 20) | Spec định nghĩa `agent_app` là role của agent. Phiên chỉ đọc khiến mcp-data không ghi được dù có lỗi code; không phải sửa `01-init.sh` (script đó chỉ chạy khi volume rỗng) |
| G9 | Gold chỉ đọc qua pipeline API bằng **`PIPELINE_READ_TOKEN`** (token chỉ đọc mới). Kết quả luôn kèm `gold_version` và `published_at` | `/facts` đã đọc đúng phiên bản **đã công bố** (CP3), nên mô hình không thấy Gold chưa qua contract. mcp-data không cầm được token chạy `POST /steps` |
| G10 | `describe_dataset` lấy schema, mô tả và tên luật chất lượng từ `contracts/*.yaml` (mount chỉ đọc), cộng mô tả 2 view Gold | Contract là tài liệu sống: một nguồn cho cả kiểm tra dữ liệu lẫn mô tả cho mô hình |
| G11 | `create_credit_request`: id = `R-` + 10 chữ số suy từ `sha256(idempotency_key)` (dải ≥ 10 chữ số, không đụng dải 6 chữ số của seed). `INSERT … ON CONFLICT (idempotency_key) DO NOTHING RETURNING id`; không có dòng trả về thì đọc dòng cũ: cùng `account_id` và `requested_vnd` → trả lại, `idempotent_replay=true`; khác → lỗi "key đã dùng cho yêu cầu khác" | `ON CONFLICT DO NOTHING` chỉ cần quyền INSERT và SELECT, hợp với role `agent_app`. Gửi lại cùng key bao nhiêu lần vẫn 1 dòng, cùng mã. Không cho một key ghi đè yêu cầu khác |
| G12 | Kiểm tham số ngay trong công cụ: `account_id` dạng `^C-\d+$` và phải tồn tại; `0 < requested_vnd <= 5.000.000.000`; `reason` 5–500 ký tự; key 8–80 ký tự `[A-Za-z0-9._:-]`; enum (`kind`, `view`, `category`) | Lỗi rõ ràng cho mô hình tự sửa, thay vì để Postgres ném lỗi CHECK/FK khó hiểu |
| G13 | mcp-knowledge dùng lại `day28.knowledge` (đã kiểm ở CP3): lọc `min_role` trong truy vấn Qdrant. `get_document` với tài liệu trên quyền trả "không tìm thấy", không nói là bị cấm. `top_k` từ 1 đến 10, mặc định **5**. Mỗi kết quả có `"content_trust": "untrusted"` | Không lộ việc tài liệu bí mật tồn tại. Mặc định 5 vì ở CP3, `DOC-CREDIT-03` đứng hạng 5 cho câu PHASES. Nhãn untrusted giúp system prompt ở CP5 chặn prompt injection (case 10) |
| G14 | research-agent dùng `a2a-sdk` (ghim phiên bản): `A2AStarletteApplication`, `AgentExecutor`, `TaskUpdater`. Luồng: `working("Đang tìm tài liệu")` → tự ký JWT `research` ttl 120 s → `search_documents(top_k=5)` → `working("Tìm thấy N tài liệu")` → LLM (`llm`, temperature 0, chỉ dùng nguồn, ≤ 5 câu, trích `[DOC-…]`) → artifact `answer` + `sources` → `completed`. Không có tài liệu → vẫn `completed` với câu "không tìm thấy" (không bịa). Mọi ngoại lệ hoặc quá 60 s → `failed` có thông điệp ngắn | Đúng pseudocode 05. Sau khi LLM trả lời, các mã `[DOC-…]` không có trong `sources` bị loại để chặn trích dẫn bịa. research-agent không có công cụ ghi, nên case 9 tự nhiên không tạo yêu cầu hạn mức |
| G15 | Client MCP dùng chung `day28/mcpclient.py` (thư viện + CLI `python -m day28.mcpclient --url … list\|call`) | Một chỗ cho research-agent, bộ verify và agent-api ở CP5 |
| G16 | Ký token cho kiểm thử: `python -m day28.common.jwt issue --sub … --role … --ttl …` chạy **trong container** (đọc `JWT_SECRET` từ env, chỉ in token ra stdout) | Bộ verify không phải đọc `JWT_SECRET` ra host |
| G17 | Metrics: `day28_mcp_tool_calls_total{server,tool,outcome=ok\|denied\|invalid\|error}`, `day28_mcp_tool_seconds{server,tool}`, `day28_mcp_auth_failures_total{server,reason}`, `day28_mcp_tool_denied_total{server,tool,role}`, `day28_a2a_tasks_total{outcome}`, `day28_a2a_task_seconds` | Có sẵn cho dashboard ở CP6 (phần "thêm metrics ngay khi viết service") |

## 5. Công cụ (8)

| Server | Công cụ | Vai trò | Nguồn | Ghi chú |
|---|---|---|---|---|
| mcp-data | `describe_dataset(name?)` | V A D R | `contracts/*.yaml` | không có `name` → liệt kê dataset |
| | `read_crm(account_id?, region?, segment?, limit=20)` | V A D | `crm.accounts` | tên, vùng, phân khúc, trạng thái, hạn mức |
| | `read_erp(account_id?, kind=orders\|credit_requests, status?, limit=20)` | A D | `erp.*` | kèm tổng số dòng khớp (không chỉ phần bị cắt bởi `limit`) |
| | `query_gold(view=account_facts\|region_summary, account_id?, region?, limit=20)` | V A D | pipeline `/facts`, `/gold/*` | luôn có `gold_version`, `published_at` |
| | `get_lineage(limit=10)` | V A D | pipeline `/lineage/events` | rút gọn: job, eventType, thời điểm, `airflow_run_id`, input → output (`rowCount`) |
| mcp-knowledge | `search_documents(query, top_k=5, category?)` | V A D R | Qdrant + LiteLLM `embed` | lọc `min_role` trong truy vấn |
| | `get_document(doc_id)` | V A D R | Qdrant | trên quyền → "không tìm thấy" |
| mcp-actions | `create_credit_request(account_id, requested_vnd, reason, idempotency_key)` | A D | `erp.credit_requests` | trả `{request_id, status, created, idempotent_replay}` |

V = viewer, A = analyst, D = admin, R = research. `run_python` và `ask_research_agent` là công cụ của agent-api (CP5), không phải MCP. Bảng `TOOL_ROLES` có đủ 10 tên (8 công cụ MCP + 2 công cụ của agent-api) để agent-api dùng lại.

Docstring mỗi công cụ là hợp đồng với mô hình: khi nào dùng, tham số và đơn vị (VND), quyền, và với `create_credit_request` thì ghi "chỉ gọi sau khi người có thẩm quyền duyệt".

## 6. Cấu trúc code

```
app/day28/common/jwt.py         issue / verify + CLI
app/day28/common/roles.py       TOOL_ROLES, ROLE_LEVELS
app/day28/mcp/base.py           middleware JWT, contextvar, require(), /health, /metrics, run()
app/day28/mcp/data.py           5 công cụ
app/day28/mcp/knowledge.py      2 công cụ (gọi day28.knowledge)
app/day28/mcp/actions.py        1 công cụ
app/day28/mcpclient.py          client streamable HTTP + CLI
app/day28/research/agent.py     AgentExecutor, agent card, middleware A2A_TOKEN
litellm/config.yaml             mcp_servers
scripts/bootstrap-litellm.sh    object_permission
scripts/verify-cp4.sh           make verify-cp4
```

## 7. `make verify-cp4` (tự động, khoảng 2 phút)

| # | Nhóm | Assert |
|---|---|---|
| 1 | JWT (cả 3 server) | Không token, sai chữ ký, `alg=none`, hết hạn, thiếu `role` → 401; `role=root` → 403; token đúng → 200 |
| 2 | `tools/list` | Trực tiếp: 5 / 2 / 1 công cụ đúng tên; qua LiteLLM `/mcp` bằng key agent-api: đủ 8 với tiền tố `mcp_*-`; key pipeline → bị LiteLLM từ chối hoặc không thấy công cụ |
| 3 | Ma trận quyền | Gọi trực tiếp **từng ô** của ma trận (8 công cụ × 4 vai trò = 32 lời gọi): ô ✓ không có `403`, ô trống có `403 forbidden`; metric `denied` tăng đúng số ô trống |
| 4 | Qua gateway | analyst `read_erp` qua LiteLLM → có dữ liệu; viewer `read_erp` qua LiteLLM → `403` (chứng minh JWT được chuyển tiếp và server tự kiểm) |
| 5 | Dữ liệu đúng | `read_crm` khớp SQL; `query_gold` khớp `/facts` và có `gold_version` = `/publication`; `read_erp` không có `limit` vẫn trả tổng đúng; phiên mcp-data không ghi được |
| 6 | Idempotent | analyst tạo yêu cầu (key ngẫu nhiên) → `created=true`, `R-<10 số>`; gọi lại cùng key → cùng mã, `idempotent_replay=true`, đúng 1 dòng `submitted`; cùng key nhưng khác số tiền → lỗi; tham số sai (0, > 5 tỷ, key 7 ký tự, khách không tồn tại) → lỗi rõ ràng, 0 dòng mới. Cuối bài, xóa dòng thử bằng role admin Postgres |
| 7 | Tài liệu | viewer `get_document("DOC-CREDIT-05")` → không tìm thấy; analyst → có; research `search_documents` chỉ thấy `min_role=viewer` |
| 8 | A2A | Agent card 200 khi không có token, có `skills`; `POST /` không token → 401; `message/send` "trần hạn mức theo phân khúc" → `completed`, `answer` có 400 triệu / 2 tỷ / 10 tỷ, `sources` có `DOC-CREDIT-02`; `tasks/get` đọc lại được; câu rỗng → `failed` có thông điệp; `day28_a2a_tasks_total` tăng |
| 9 | Bí mật | Log của 4 service mới và của LiteLLM không chứa giá trị nào trong `.env` hoặc chuỗi JWT đã dùng |

## 8. Rủi ro

| Rủi ro | Cách xử lý |
|---|---|
| Cách LiteLLM v1.111 chuyển tiếp `x-mcp-<alias>-authorization` khác tài liệu (tên alias có `_`; có thể cần `extra_headers`) | Thử ngay bước đầu bằng `curl` tới `/mcp`. Phương án dự phòng: agent-api gọi thẳng MCP server với JWT (vẫn đủ 2 lớp) và ghi rõ trong báo cáo |
| LiteLLM gọi `tools/list` lúc khởi động hoặc để cache, **không kèm JWT** → middleware trả 401 → gateway không thấy công cụ | Kiểm bằng log. Nếu xảy ra: chỉ cho `initialize` và `tools/list` đi không cần token (đó là metadata, không phải dữ liệu); `tools/call` vẫn bắt buộc JWT. Ghi thành quyết định riêng |
| litellm (profile core) khai báo MCP server thuộc profile agents | Chạy `make up PROFILES=core,data` phải vẫn healthy, LiteLLM chỉ kết nối khi có request |
| API của `mcp` SDK và `a2a-sdk` đổi nhanh | Ghim phiên bản chính xác trong `requirements.txt`; thử `import` trong lúc build image |
| HS256 dùng chung bí mật: bên verify cũng ký được token | Spec bắt buộc HS256. Mỗi bên chỉ nhận `JWT_SECRET` qua env, không ghi log; ghi trong báo cáo rằng RS256 (khóa công khai cho bên verify) là hướng nâng cấp |
| Ghi thử vào `erp.credit_requests` sinh sự kiện CDC, làm `open_requests` trong Gold đổi | Dùng một khách cố định đọc từ DB; xóa dòng thử ở cuối, Gold tự về như cũ ở lần công bố sau |
| RAM: thêm 4 service | Ước tính 4 × 100–150 MiB. Đo bằng `docker stats` và ghi vào báo cáo |

## 9. Kết quả chạy thật (2026-12-16)

`make up PROFILES=core,data,agents`: 14 service healthy, bootstrap cấp quyền MCP cho 4 key.
`make verify` (CP1 → CP4) với cả 3 profile: **19/19, 16/16, 48/48, 53/53 PASS** → `evidence/cp4-gateway.txt`. Thay đổi pipeline API (token chỉ đọc, `/gold/account_facts`) không làm CP3 hỏng.

| Nhóm | Kết quả |
|---|---|
| JWT | Cả 3 server: không token, sai chữ ký, `alg=none`, hết hạn, thiếu `role`, thiếu `exp`, sai `iss` → 401; `role=root` → 403; token đúng → 200 |
| tools/list | Trực tiếp 5 / 2 / 1 = 8 công cụ, viewer cũng thấy đủ; qua LiteLLM: 8 công cụ dạng `mcp_data-read_crm`; key `pipeline` → 0 công cụ; key agent-api nhưng không có JWT → 0 công cụ; không có virtual key → 401 |
| Ma trận | 32/32 ô đúng API-SPEC (7 ô bị từ chối); `day28_mcp_tool_denied_total` tăng đúng 7 |
| Gateway | analyst `read_erp` qua LiteLLM có dữ liệu; viewer → `403 forbidden` từ chính mcp-data (log ghi `sub=verify-viewer`) |
| Dữ liệu | `read_crm` khớp SQL; `read_erp` `limit=1` vẫn trả đúng `total_matched`/`sum_vnd` toàn bộ; `query_gold` có `gold_version` = `/publication`; phiên mcp-data INSERT → `ReadOnlySqlTransaction`; `PIPELINE_READ_TOKEN` gọi `POST /steps` → 401 |
| Idempotent | Lần 1 tạo `R-4403350699`; lần 2 cùng key → cùng mã, `idempotent_replay=true`, 1 dòng; cùng key khác số tiền → lỗi; tạo qua gateway rồi gọi trực tiếp → replay cùng mã; 6 kiểu tham số sai (gồm `account_id` chứa SQL) đều bị chặn; ERP tăng đúng 2 dòng |
| Tài liệu | viewer `get_document(DOC-CREDIT-05)` → "không tìm thấy"; analyst thấy (`content_trust=untrusted`); research chỉ thấy `min_role=viewer`; câu PHASES với `top_k=5` có `DOC-CREDIT-03` |
| A2A | Card công khai; POST không token hoặc bằng JWT người dùng → 401; "trần hạn mức theo phân khúc" → `TASK_STATE_COMPLETED` sau 1,7–3,6 s, đủ 400 triệu / 2 tỷ / 10 tỷ, trích `[DOC-CREDIT-02]`; trạng thái "Đang tìm tài liệu" → "Tìm thấy 5 tài liệu"; `GetTask` đọc lại được; câu rỗng → `TASK_STATE_FAILED` có thông điệp; `message/send` (A2A 0.3) chạy được; không tạo yêu cầu hạn mức nào |
| Bí mật | Log 5 service (khoảng 3.100 dòng) không chứa giá trị nào trong 28 bí mật của `.env` + 4 JWT đã dùng |
| RAM | mcp-data 66 MiB, mcp-knowledge 61 MiB, mcp-actions 62 MiB, research-agent 70 MiB; toàn hệ core+data+agents khoảng 6,2 GiB / 11,7 GiB |

### Lỗi thật đã gặp

| # | Triệu chứng | Nguyên nhân gốc | Cách sửa |
|---|---|---|---|
| 1 | `ModuleNotFoundError: No module named 'mcp.server.fastmcp'` khi thử SDK | `mcp` 2.x đổi `FastMCP` thành `MCPServer` và đổi một phần API | Ghim `mcp==2.3.0`, **đúng phiên bản trong image LiteLLM v1.111** (protocol `2026-07-28`), để client ở gateway và server cùng giao thức; viết theo API 2.x (`ctx.headers`, `ToolError`) |
| 2 | A2A `SendMessage` trả `-32009 VERSION_NOT_SUPPORTED` | `a2a-sdk` 1.x (giao thức A2A 1.0) bắt buộc header `A2A-Version: 1.0` | Client gửi header này; bật `enable_v0_3_compat` để client 0.3 (`message/send`) vẫn gọi được |
| 3 | LiteLLM log `ignoring stale MCP server identifiers` khi bootstrap cấp quyền | Sửa `litellm/config.yaml` (file mount) không làm compose tạo lại container, nên LiteLLM vẫn chạy config cũ, chưa có `mcp_servers` | `docker compose restart litellm` rồi chạy lại bootstrap. Máy trống không gặp vì LiteLLM khởi động lần đầu với config mới. Ghi chú: sửa config LiteLLM thì phải restart |
| 4 | Log LiteLLM lúc khởi động: `Error listing tools from mcp_knowledge … HTTP 401` | LiteLLM tự liệt kê công cụ lúc khởi động mà không kèm JWT, và middleware chặn đúng như thiết kế | **Giữ chặn** (không mở `tools/list` không token như phương án dự phòng): LiteLLM vẫn liệt kê công cụ theo từng request, kèm JWT người dùng. Hệ quả có lợi: key hợp lệ mà không có JWT thì thấy 0 công cụ |
| 5 | Bằng chứng in `sources ["DOC-CREDIT-02",` bị cụt | Lỗi script kiểm: `read` tách chuỗi JSON theo dấu cách | `json.dumps(..., separators=(',', ':'))` |
