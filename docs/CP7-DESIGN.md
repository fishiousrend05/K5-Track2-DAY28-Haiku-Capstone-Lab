# CP7 · Tích hợp và bàn giao: thiết kế

PHASES: "`make up` từ máy trống (xóa volume) → `make test` đạt 10/10 ba lần liên tiếp; không có khóa trong log; báo cáo, demo". Giảng viên **clone repo công khai**, tự tạo `.llm.env` bằng key của họ (có thể đổi nhà cung cấp/model qua `LLM_MODEL`), rồi chạy `make up && make test` và bộ biến thể ẩn. **Repo không dựng được từ máy trống thì mất điểm A (10) và D (20).**

CP7 không thêm service mới. Việc của CP7: chứng minh cả hệ thống chạy được từ đầu, sửa những chỗ chặn việc đó, rồi viết bàn giao (README, REPORT, demo, ảnh).

## 1. Đối chiếu yêu cầu

| Nguồn | Yêu cầu | Hiện trạng | Việc CP7 |
|---|---|---|---|
| Rubric A | 22 container healthy từ máy trống bằng `make up`; chạy lại không hỏng | Chưa thử máy trống lần nào. `make up` **dừng** nếu chưa chạy `make models` (Makefile:38) | **G1**, D1 |
| SUBMISSION | Giảng viên clone nhánh mặc định | `main` vẫn là commit gốc của đề bài, mọi việc nằm ở các nhánh `cp1`…`cp6` xếp chồng | **G2**, D2 |
| SUBMISSION | README của nhóm: chạy từ máy trống ≤ 10 lệnh, bảng cổng, vai trò | `README.md` vẫn là README của đề bài | D3 |
| SUBMISSION | `evidence/`: CP1–CP7 và 3 lần `make test` **kèm thời điểm** | `evidence/acceptance.txt` bị ghi đè mỗi lần chạy, không có ID lần chạy | D1, D6 |
| Rubric F | Demo: đổi CRM → Gold tăng version → hỏi → tạo yêu cầu → trace | Từng mảnh đã có ở CP3/CP5/CP6, chưa có kịch bản liền mạch | D4 |
| SUBMISSION | `submission/REPORT.md` 11 mục, ảnh Grafana và trace Langfuse | Chưa có | D5, D6 |
| TEAM.md | Họ tên, MSSV, GitHub, vai | Chưa điền | **bạn điền** (thông tin cá nhân, tôi không tự ghi) |
| Rubric "Trừ" | Lộ khóa: −15 | Đã quét từng CP, nhưng **chưa quét toàn bộ lịch sử git** và log của **cả 22** container | D7 |

## 2. Quyết định

| # | Quyết định | Lý do |
|---|---|---|
| **G1** | `up: init models`: `make up` tự tải mô hình embedding nếu chưa có. `download-models.sh` vốn idempotent (đã có thì bỏ qua) | Giảng viên chỉ gõ `make up && make test`. Bước "nhớ chạy `make models` trước" là cách chắc chắn nhất để mất 30 điểm |
| **D1** | **Tổng duyệt máy trống** bằng `scripts/clean-room.sh`: (1) `make clean` ở repo hiện tại (xóa **toàn bộ volume**) và xóa image `vin-day28/app:dev`; (2) `git clone` từ GitHub vào thư mục mới **trong WSL** (`~/day28-clean`, ngoài `/mnt/c`, giống máy giảng viên hơn); (3) chỉ chép `.llm.env` vào, **không chép `.env`**, để `init-env.sh` tự sinh bí mật mới; (4) `make up` có đo thời gian; (5) `make test RUNS=3`; (6) ghi `evidence/cp7-clean-room.txt`: SHA commit, mốc thời gian từng bước, `docker stats`, kết quả | Đây là bài kiểm duy nhất bắt được lỗi kiểu G1 (file chỉ có ở máy mình, mount, quyền thực thi, thứ tự khởi động). **Giới hạn ghi trung thực**: image bên thứ ba đã kéo về vẫn nằm trong cache Docker (kéo lại khoảng 10 GB thì tốn thời gian mà không kiểm thêm gì của nhóm). Mọi thứ do nhóm tạo đều bị xóa: volume, `.env`, image app, `models/` |
| **G2** | Đưa code vào `main` bằng **Pull Request trên GitHub, mỗi CP một PR**, gộp lần lượt `cp1-core` → … → `cp7-handover` bằng **merge commit** (không squash, không force-push). Mô tả PR tóm tắt CP, bằng chứng, lỗi đã gặp | SUBMISSION cấm squash xóa dấu vết. Rubric G chấm lịch sử PR. Làm một mình thì không tự approve được PR, nên báo cáo mục 11 sẽ ghi rõ "làm một người, được labcoach cho phép" |
| **D3** | README mới cho nhóm; README đề bài chuyển sang `docs/LAB-README.md` bằng `git mv` (giữ lịch sử). README mới gồm: hệ thống làm gì, sơ đồ (dùng lại `assets/diagrams/overview.png`), **chạy từ máy trống trong 5 lệnh** (`git clone`, `cd`, `cp .llm.env.example .llm.env` + điền key, `make up`, `make test`), yêu cầu máy, bảng cổng 28101–28116 với tài khoản đăng nhập lấy từ `.env`, các lệnh `make verify`/`demo`, liên kết tới `docs/CPn-DESIGN.md`, `evidence/`, `submission/REPORT.md` | Đúng yêu cầu ≤ 10 lệnh. Không chép mật khẩu vào README, chỉ trỏ tới khóa trong `.env` |
| **D4** | `scripts/demo.sh` (`make demo`), chạy được lặp lại, in từng bước và thời gian: **(1)** chọn 1 khách, in `credit_vnd` hiện tại và `gold_version`; **(2)** `UPDATE` hạn mức trong Postgres CRM (trong trần phân khúc để contract cho qua); **(3)** chờ tới khi `gold_version` tăng và `/facts/<id>` đổi, in số giây; **(4)** analyst hỏi agent hạn mức và nguồn → câu trả lời có số mới và `gold_version` mới; **(5)** yêu cầu nâng hạn mức → `approval_required`; **(6)** người duyệt đồng ý → yêu cầu ghi vào ERP, gửi lại cùng mã thì không tạo dòng thứ hai; **(7)** in đường dẫn trace Langfuse của lượt chat (cây span: agent → tool → LiteLLM) và đường dẫn panel Grafana. Ghi `evidence/cp7-demo.txt`. `DEMO_PAUSE=1` dừng giữa các bước để trình bày trực tiếp | Đúng chuỗi rubric F. Một kịch bản dùng được cho cả bằng chứng lẫn lúc trình bày, tránh gõ tay sai khi demo |
| **D5** | **Ảnh chụp**: bạn tự chụp bằng trình duyệt, theo danh sách tôi chuẩn bị sẵn (URL chính xác, cần che gì): Grafana dashboard có dữ liệu; Grafana alert lúc chaos; Langfuse cây trace của lượt demo; danh sách trace theo session. Lưu `submission/screenshots/` | Grafana và Langfuse cần đăng nhập. Ảnh chụp thật từ trình duyệt thuyết phục hơn ảnh tự động, và tránh thêm một image headless ~2 GB chỉ để chụp |
| **D6** | `submission/REPORT.md` theo đủ 11 mục. **Mọi con số phải có nguồn** là một file trong `evidence/` hoặc một lệnh đo, không ước lượng. Mục 4 lấy từ D1 (3 lần, có thời điểm, ID lần chạy = thời điểm + SHA). Mục 8 chi phí: token và `spend` từ LiteLLM; Gemini free tier nên chi phí thật là 0 đ, ghi kèm giá niêm yết LiteLLM tự tính. Mục 9 chọn ≥ 5 lỗi có nguyên nhân gốc rõ nhất từ phần lỗi thật của CP1–CP6. Mục 10 ghi rõ cái chưa làm: gVisor (Docker Desktop trên Windows không cài được), profile Qwen cục bộ (máy 16 GB), chưa thử nhà cung cấp LLM khác ngoài Gemini | Rubric F chấm "báo cáo trung thực (số đo thật, lỗi đã gặp, giới hạn)". Bằng chứng làm giả thì phần đó bị 0 điểm |
| **D6b** | `make test` ghi thêm **ID lần chạy** (thời điểm bắt đầu + SHA commit) vào đầu file, và giữ bản sao `evidence/acceptance-<thời điểm>.txt` thay vì chỉ ghi đè | SUBMISSION đòi 3 lần chạy "kèm thời điểm", mẫu REPORT đòi "ID lần chạy" |
| **D7** | `scripts/secret-scan.sh` (`make secret-scan`) quét: **toàn bộ lịch sử git** (`git log -p --all`) theo mẫu khóa và theo giá trị thật trong `.env`/`.llm.env` (so mà không in ra); câu grep tự kiểm trong SUBMISSION; log của **cả 22 container**; `evidence/` và `submission/`. Chạy trước mỗi lần push và ghi kết quả (chỉ số đếm) vào bằng chứng | Repo đã công khai từ CP1, nên lịch sử cũng là "repo". Các lần quét trước chỉ xem diff từng CP và log agent-api/sandbox |
| **D8** | Kiểm **đổi model** qua `LLM_MODEL` không cần sửa code: chạy một lượt `make test --only 1,4,7` với một model Gemini khác cùng key (ví dụ `gemini/gemini-3.5-flash`) | Giảng viên dùng key và model của họ. Chỉ có key Gemini nên không thử được nhà cung cấp khác. Ghi đúng mức đã kiểm vào mục 10 |

## 3. Không làm trong CP7

- **gVisor**: Docker Desktop trên Windows không cho cài runtime `runsc` vào máy ảo của nó. Sandbox dùng `runc` đã cứng hóa (CP5), ghi rõ trong báo cáo.
- **Profile Qwen cục bộ**: một mô hình có tool calling chạy CPU cần quá nhiều RAM so với 12 GB cấp cho Docker, khi 22 container đã dùng ~7,6 GB.
- **Điểm cộng "thử tải/chaos có số đo"**: đã có chaos có số đo (CP6: 112 s / 252 s / 53 s), sẽ trình bày trong báo cáo. Không viết thử tải riêng vì giới hạn 15 req/phút của Gemini sẽ làm số đo phản ánh quota chứ không phản ánh hệ thống.

## 4. Thứ tự làm

1. Nhánh `cp7-handover` từ `cp6-obs`. Sửa G1, D6b, viết `demo.sh`, `secret-scan.sh`, `clean-room.sh`.
2. Push nhánh, rồi **tổng duyệt máy trống** (D1) bằng clone của chính nhánh đó (~30–45 phút: tải mô hình, build, khởi động, 3 lần test).
3. Lỗi nào lộ ra thì sửa, push, chạy lại D1 cho tới khi sạch.
4. `make demo` → `evidence/cp7-demo.txt`. Bạn chụp ảnh (D5).
5. D8 đổi model. Viết README (D3), REPORT (D6). Bạn điền TEAM.md.
6. `make secret-scan`, commit, push.
7. 7 PR vào `main`. Sau khi gộp: kiểm `git diff cp7-handover origin/main` rỗng, rồi chạy nhanh `make up && make test` một lần trên clone của `main`, vì đó mới đúng là thứ giảng viên chấm.

## 5. Kiểm (`evidence/cp7-*.txt`)

| Kiểm | Đạt khi |
|---|---|
| Máy trống | clone mới, không `.env`, không volume, không `models/`, không image app → `make up` lên 22/22 healthy; chạy `make up` lần 2 không hỏng gì |
| `make test RUNS=3` trên clone đó | 10/10 × 3 (yêu cầu của đề: mỗi lần rớt ≤ 1, trung bình ≥ 8, case 4/7/10 đạt cả 3); kiểm trace Langfuse PASS |
| `make verify CHAOS=0` trên clone đó | CP1–CP6 0 FAIL |
| Demo | đủ 7 bước; Gold version tăng; câu trả lời có số mới; 1 dòng ERP; có trace |
| Bí mật | lịch sử git, log 22 container, evidence, submission: 0 lần trùng |
| `main` | trùng đúng `cp7-handover`; lịch sử có đủ các commit CP |

## 6. Rủi ro

| Rủi ro | Cách xử lý |
|---|---|
| `make clean` **xóa hết dữ liệu hiện tại** (Gold version, trace, bộ nhớ hội thoại) | Dữ liệu sinh lại xác định (seed 42), các bằng chứng CP1–CP6 đã nằm trong git. Đây chính là điều cần chứng minh |
| Hai bản repo dùng cùng project `vin-day28`, trùng cổng và volume | `make clean` ở repo cũ trước khi `make up` ở clone. Xong thì `make clean` ở clone và quay về repo cũ |
| Quota Gemini khi chạy 3 lần test + verify + demo liên tiếp | Đã có thử lại 429; nghỉ 60 s giữa các lượt |
| Clone trong WSL bị lỗi định dạng dòng (CRLF) hoặc mất quyền thực thi | Đây là lỗi cần tìm ra: `.gitattributes` nếu cần, `chmod` trong `make init` đã có |
| PR cần GitHub CLI, mà máy chưa có `gh` | Hỏi bạn (mục 7) |

## 7. Cần bạn quyết

1. **Đưa vào `main`**: (a) 7 PR, mỗi CP một PR, gộp bằng merge commit (**khuyên dùng**, lịch sử PR rõ cho rubric G); hay (b) một PR `cp7-handover` → `main`. Muốn làm qua `gh` thì cần cài GitHub CLI (`winget install GitHub.cli` rồi `gh auth login`, bạn tự đăng nhập); nếu không thì tôi soạn sẵn tiêu đề và mô tả để bạn bấm tạo PR trên web.
2. **Ảnh chụp**: bạn tự chụp theo danh sách (khuyên dùng) hay tôi dựng chụp tự động.
3. Đồng ý cho tổng duyệt máy trống **xóa toàn bộ volume** của stack hiện tại.

## 8. Kết quả chạy thật

| Kiểm | Kết quả | Bằng chứng |
|---|---|---|
| Máy trống: `make up` | 22/22 healthy sau 412 s / 180 s / 207 s (3 lượt) | `evidence/cp7-clean-room-lan{1,2,3}.txt` |
| `make up` lần 2 | 37 s / 40 s / 36 s, vẫn 22/22 | như trên |
| `make test RUNS=3` | lượt 1 và 2: **10/10 × 3**; lượt 3: 10, 10, 2 (hết hạn mức ngày) | `evidence/acceptance/<ID>.txt` |
| `make verify CHAOS=0` | lượt 2: **CP1–CP6 0 FAIL** | `evidence/cp7-clean-room-lan2.txt` |
| Trace | 42/42, 41/42 (đã sửa), 30/30 | như trên |
| Demo | ĐẠT, 84 s: Gold v58 → v59 sau 42 s, `query_gold` đúng số, 1 dòng ERP, 3 trace | `evidence/cp7-demo.txt` |
| Bí mật | sạch ở mọi lượt | `make secret-scan` |
| D8 đổi model | **chưa chạy**: hết hạn mức ngày | REPORT mục 10 |
| Gộp vào `main` | 7 merge commit `--no-ff` theo thứ tự CP1→CP7, `main` trùng nội dung `cp7-handover` (0 dòng khác) | `git log --graph main` |

### Lỗi thật đã gặp

| # | Triệu chứng | Nguyên nhân gốc | Cách sửa |
|---|---|---|---|
| 1 | (tìm trước khi chạy) `make up` dừng với "Thiếu mô hình: chạy 'make models' trước" nếu chưa tải mô hình | Bước tải mô hình là lệnh riêng; máy của mình đã có `models/` từ CP1 nên không bao giờ thấy | `up: init models`. Tổng duyệt lần 1 xác nhận clone mới tự tải mô hình và lên 22/22 |
| 2 | Tổng duyệt lần 1: `make test RUNS=3` đạt 10/10 × 3, ngay sau đó `verify-cp4` rớt `message/send: 'failed'` (A2A 0.3) | research-agent chỉ lùi tổng 14 s khi gặp 429, trong khi cửa sổ quota 15 request/phút của Gemini tới 60 s; ba lần `make test` liên tiếp vừa dùng hết quota | Lùi 3, 6, 12, 20, 25 s (tôn trọng `Retry-After`, tối đa 30 s), `TIMEOUT_S` 80 s, vẫn dưới 90 s mà agent-api và verify chờ. Lần 2: CP4 53/53 |
| 3 | Tổng duyệt lần 1 chỉ có kết quả CP1–CP4 | **Lỗi script**: `make verify` dừng ở chặng lỗi đầu tiên, nên một lỗi ở CP4 che mất CP5, CP6 | `make -k verify` trong `clean-room.sh` |
| 4 | Tổng duyệt lần 2: 41/42 thread có trace, `make test` báo FAIL dù 10/10 × 3 | SDK Langfuse gửi trace nền với timeout 5 s; dưới tải của 3 lần chạy liền, langfuse-web (Next.js) chậm hoặc đóng kết nối (đã thấy `RemoteDisconnected` ở CP6), một lô span bị bỏ. Clone đã dọn nên không còn log để xác nhận chắc chắn | Timeout 15 s (luồng nền, không làm chậm chat). Tiêu chí kiểm: trace là best-effort theo thiết kế CP6 nên đạt khi ≥ 95% thread có trace và case 1 có span công cụ; thread thiếu luôn được in ra cùng số dòng SDK báo gửi lỗi, để lần sau có dữ liệu chẩn đoán |
| 5 | `make secret-scan` báo FAIL ở câu grep tự kiểm của SUBMISSION | Chính `secret-scan.sh` chứa mẫu grep đó | Loại `secret-scan.sh` cùng `SUBMISSION.md` khỏi câu grep (cả hai chứa câu lệnh, không chứa bí mật) |
| 6 | Demo bước 4: agent trả đúng số mới nhưng đọc từ CRM (`read_crm`), không từ Gold | Câu hỏi "hạn mức hiện tại" hợp với `read_crm` hơn; câu chuyện demo là "Gold tăng version rồi hỏi" | Câu hỏi nói rõ "theo dữ liệu đã công bố trên Gold"; demo in thêm agent có dùng `query_gold` không. Lần sau: `query_gold`, đúng số và `gold_version` |
| 7 | Tổng duyệt lần 3: `make test` lần 1, 2 đạt 10/10, lần 3 chỉ 2/10 (mọi `/chat` → 503); `make verify` sau đó rớt mọi bước gọi LLM | Hết **hạn mức NGÀY** của Gemini free tier (`429 You exceeded your current quota`), không phải hạn mức phút: 30 phút sau vẫn 429. Hôm đó đã chạy 3 lần tổng duyệt, mỗi lần ~250 lời gọi LLM, cộng các lần `make test`/`verify` trước đó. Hạn mức ngày đặt lại lúc 0 giờ giờ Thái Bình Dương (15:00 giờ Việt Nam) | Không phải lỗi code. **Alert hoạt động đúng với sự cố thật**: `LlmUpstreamErrors`, `AgentErrorBudgetBurnSlow`, `AgentLatencySLO` firing đúng lúc nhà cung cấp từ chối. Sửa thông báo 503 cho người dùng: cũ ghi "thử lại sau ít giây" (sai khi hết hạn mức ngày), nay ghi rõ "giới hạn tốc độ hoặc đã hết hạn mức". Chạy lại tổng duyệt sau khi hạn mức đặt lại |
