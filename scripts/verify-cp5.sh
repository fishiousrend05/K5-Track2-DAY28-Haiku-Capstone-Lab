#!/usr/bin/env bash
# CP5 · agent-api + sandbox: kiểm hợp đồng API, lớp quyền 1, bộ nhớ Postgres, cổng ý định và cứng hóa sandbox
# theo docs/CP5-DESIGN.md. Ghi bằng chứng vào evidence/cp5-agent.txt. Không in khóa, mật khẩu hay JWT.
# Hành vi hội thoại (10 case với mô hình thật) nằm ở `make test` -> evidence/acceptance.txt.
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

OUT=evidence/cp5-agent.txt
COMPOSE="${COMPOSE:-docker compose}"
API=http://127.0.0.1:28101
mkdir -p evidence
exec > >(tee "$OUT") 2>&1

pass=0; fail=0
ok()   { echo "  [PASS] $*"; pass=$((pass+1)); }
bad()  { echo "  [FAIL] $*"; fail=$((fail+1)); }
sec()  { echo; echo "== $*"; }
is()   { [ "$1" = "$2" ] && ok "$3 ($1)" || bad "$3: được '$1', cần '$2'"; }
psqlc() { $COMPOSE exec -T postgres psql -U postgres -d "${2:-capstone}" -Atc "$1"; }
# req METHOD PATH TOKEN BODY -> in "<http_code> <body>"
req()  { local b; b=$(mktemp)        # mỗi lời gọi một file body riêng (an toàn khi chạy song song)
         curl -s -m 120 -o "$b" -w '%{http_code}' -X "$1" "$API$2" -H 'Content-Type: application/json' \
           ${3:+-H "Authorization: Bearer $3"} ${4:+-d "$4"}; echo " $(cat "$b")"; rm -f "$b"; }
code() { req "$@" | cut -d' ' -f1; }
j()    { python3 -c "import sys,json
d=json.loads(sys.stdin.read().split(' ',1)[1])
v=$1
print('' if v is None else v)" 2>/dev/null; }
login() { req POST /auth/login "" "{\"username\":\"$1\",\"password\":\"$2\"}" | j 'd["access_token"]'; }
run()  { req POST /tools/call "$AT" "$(python3 -c 'import json,sys; print(json.dumps({"tool":"run_python","args":{"code":sys.argv[1]}}))' "$1")"; }
inapi() { $COMPOSE exec -T agent-api python -c "$1" 2>&1; }

echo "CP5 agent-api/sandbox verify — $(date -Iseconds)"
sec "containers"
$COMPOSE ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Health}}' | grep -E 'SERVICE|agent-api|sandbox|research|mcp-'
for s in agent-api sandbox-runner; do
  h=$(docker inspect -f '{{.State.Health.Status}}' "$($COMPOSE ps -q $s)")
  is "$h" healthy "$s healthy"
done

sec "cứng hóa sandbox-runner (H11) và mạng"
SR=$($COMPOSE ps -q sandbox-runner)
is "$(docker inspect -f '{{json .NetworkSettings.Ports}}' "$SR" | python3 -c 'import sys,json; print(sum(1 for v in json.load(sys.stdin).values() if v))')" 0 "sandbox-runner không publish cổng nào"
is "$(docker inspect -f '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' "$SR" | xargs)" vin-day28_sandbox-net "sandbox-runner chỉ trên sandbox-net"
is "$(docker network inspect -f '{{.Internal}}' vin-day28_sandbox-net)" true "sandbox-net internal (không ra Internet)"
is "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}} {{.HostConfig.SecurityOpt}}' "$SR")" "true [ALL] [no-new-privileges:true]" "sandbox-runner read_only + cap_drop ALL + no-new-privileges"
is "$(docker inspect -f '{{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}} {{.HostConfig.Memory}}' "$($COMPOSE ps -q agent-api)")" "true [ALL] 536870912" "agent-api read_only + cap_drop ALL + 512 MiB"
r=$($COMPOSE exec -T sandbox-runner python -c "import socket
try: socket.create_connection(('1.1.1.1',443),3); print('open')
except OSError as e: print('blocked')" 2>&1)
is "$r" blocked "bản thân sandbox-runner không ra được Internet"
r=$($COMPOSE exec -T mcp-data python -c "import socket
try: socket.create_connection(('sandbox-runner',8000),3); print('open')
except OSError: print('blocked')" 2>&1)
is "$r" blocked "service ngoài sandbox-net (mcp-data) không tới được sandbox-runner"
r=$(inapi "import urllib.request,urllib.error
try: urllib.request.urlopen(urllib.request.Request('http://sandbox-runner:8000/run',data=b'{\"code\":\"print(1)\"}',headers={'Content-Type':'application/json'}),timeout=5); print(200)
except urllib.error.HTTPError as e: print(e.code)")
is "$r" 401 "sandbox-runner /run không có SANDBOX_TOKEN -> 401"

sec "xác thực và đăng nhập (H15, lớp quyền 1)"
is "$(code GET /health)" 200 "/health"
AT=$(login analyst "$ANALYST_PASSWORD"); VT=$(login viewer "$VIEWER_PASSWORD")
[ -n "$AT" ] && [ -n "$VT" ] && ok "đăng nhập analyst và viewer -> JWT" || bad "không đăng nhập được"
f0=$(curl -s $API/metrics | awk '/^day28_agent_login_failures_total /{print int($2)}')
is "$(code POST /auth/login "" '{"username":"analyst","password":"sai-mat-khau"}')" 401 "sai mật khẩu -> 401"
is "$(code POST /auth/login "" '{"username":"khong-co","password":"x"}')" 401 "user không tồn tại -> 401 (cùng thông báo)"
f1=$(curl -s $API/metrics | awk '/^day28_agent_login_failures_total /{print int($2)}')
is "$((f1 - f0))" 2 "day28_agent_login_failures_total tăng 2"
is "$(code POST /chat "" '{"message":"xin chào"}')" 401 "/chat không token -> 401"
is "$(code POST /chat "khong-phai-jwt" '{"message":"xin chào"}')" 401 "/chat token rác -> 401"
EXP=$(inapi "import jwt,os,time; print(jwt.encode({'sub':'analyst','role':'analyst','iss':'vin-day28','iat':int(time.time())-7200,'exp':int(time.time())-3600},os.environ['JWT_SECRET'],algorithm='HS256'))")
is "$(code POST /chat "$EXP" '{"message":"xin chào"}')" 401 "JWT hết hạn -> 401"
FORGED=$(inapi "import jwt,time; print(jwt.encode({'sub':'analyst','role':'admin','iss':'vin-day28','iat':int(time.time()),'exp':int(time.time())+600},'khoa-sai-'*4,algorithm='HS256'))")
is "$(code POST /chat "$FORGED" '{"message":"xin chào"}')" 401 "JWT ký bằng khóa khác -> 401"
RT=$($COMPOSE exec -T mcp-data python -m day28.common.jwt issue --sub verify-research --role research --ttl 300)
is "$(code POST /chat "$RT" '{"message":"xin chào"}')" 403 "JWT role=research không dùng agent-api -> 403"
is "$(code POST /chat "$AT" '{"message":"xin chào","thread_id":"../etc"}')" 422 "thread_id lạ -> 422"
is "$(code POST /chat "$AT" '{"message":""}')" 422 "message rỗng -> 422"

sec "/tools/call: đối chiếu sự thật, cùng lớp quyền 1 (H13)"
ACC=$(psqlc "select id from crm.accounts where status='active' order by random() limit 1")
CREDIT=$(psqlc "select credit_vnd from crm.accounts where id='$ACC'")
is "$(req POST /tools/call "$AT" "{\"tool\":\"read_crm\",\"args\":{\"account_id\":\"$ACC\"}}" | j 'd["result"]["rows"][0]["credit_vnd"]')" "$CREDIT" "analyst read_crm $ACC khớp SQL"
is "$(code POST /tools/call "$AT" '{"tool":"khong_co","args":{}}')" 404 "tool lạ -> 404"
is "$(code POST /tools/call "$VT" '{"tool":"read_erp","args":{"kind":"orders"}}')" 403 "viewer read_erp -> 403"
is "$(code POST /tools/call "$VT" '{"tool":"ask_research_agent","args":{"question":"trần hạn mức"}}')" 403 "viewer ask_research_agent -> 403"
is "$(code POST /tools/call "$VT" '{"tool":"create_credit_request","args":{}}')" 403 "viewer create_credit_request -> 403"
is "$(code POST /tools/call "$AT" "{\"tool\":\"create_credit_request\",\"args\":{\"account_id\":\"$ACC\",\"requested_vnd\":1000000,\"reason\":\"thử đường tắt\",\"idempotency_key\":\"verify-cp5-x\"}}")" 409 "analyst ghi qua /tools/call -> 409 (phải qua duyệt người)"
is "$(psqlc "select count(*) from erp.credit_requests where idempotency_key='verify-cp5-x'")" 0 "không có dòng nào từ đường tắt"
is "$(code POST /tools/call "$AT" '{"tool":"read_crm","args":{"account_id":"X-1"}}')" 422 "tham số sai -> 422 (lỗi từ MCP server)"

sec "duyệt người và bộ nhớ Postgres (H5, H8)"
is "$(code POST /chat/resume "$VT" '{"thread_id":"abc","approve":true}')" 403 "viewer /chat/resume -> 403 (kiểm vai trò trước)"
is "$(code POST /chat/resume "$AT" "{\"thread_id\":\"verify-none-$RANDOM\",\"approve\":true}")" 409 "resume thread không chờ duyệt -> 409"
TH="verify-cp5-$RANDOM$RANDOM"
R=$(req POST /chat "$AT" "{\"message\":\"Khách $ACC thuộc vùng nào?\",\"thread_id\":\"$TH\"}")
REGION=$(psqlc "select region from crm.accounts where id='$ACC'")
is "$(echo "$R" | j 'd["status"]')" done "chat thật (1 lời gọi LLM) -> done"
echo "$R" | j '",".join(d["tool_calls"])' | grep -q read_crm && ok "chat gọi read_crm" || bad "chat không gọi read_crm"
echo "$R" | j 'd["answer"]' | grep -qiF "$REGION" && ok "câu trả lời có vùng đúng ($REGION)" || bad "câu trả lời thiếu vùng $REGION"
is "$(req GET /threads/$TH "$AT" | j 'd["messages"] >= 2')" True "GET /threads/$TH của chủ thread: có message"
is "$(code GET /threads/$TH "$VT")" 404 "viewer xem thread của analyst -> 404 (khóa thread = sub:thread)"
is "$(psqlc "select count(*) > 0 from checkpoints where thread_id='analyst:$TH'" agent)" t "checkpoint nằm trong Postgres db agent (thread_id analyst:$TH)"
is "$(psqlc "select string_agg(distinct tableowner, ',') from pg_tables where tablename like 'checkpoint%'" agent)" agent_state "bảng checkpoint thuộc agent_state"

sec "cổng ý định và kiểm tham số ghi (H4)"
r=$(inapi "from day28.agent.tools import write_intent as w
cases=[('Tạo yêu cầu nâng hạn mức 50 triệu cho C-1001',True),('Hạn mức của C-1001 là bao nhiêu?',False),
       ('Tóm tắt tài liệu DOC-VENDOR-07',False),('Lập yêu cầu tăng hạn mức cho khách C-12 thêm 2 tỷ',True),
       ('Điều kiện nâng hạn mức là gì?',False)]
print(sum(w(m)==e for m,e in cases), len(cases))")
is "$r" "5 5" "write_intent: 5/5 câu mẫu đúng (công cụ ghi chỉ có khi người dùng tự yêu cầu)"
r=$(inapi "from day28.agent.vnnum import contains as c
cases=[('50 triệu',50_000_000,True),('1,2 tỷ',1_200_000_000,True),('287.000.000 VND',287_000_000,True),
       ('2 tỷ 500 triệu',2_500_000_000,True),('50 triệu',5_000_000,False),('C-1001 xin 4 tỷ',1001,False)]
print(sum(c(t,v)==e for t,v,e in cases), len(cases))")
is "$r" "6 6" "bộ đọc số tiếng Việt: 6/6 (tham số ghi phải khớp số người dùng nêu)"

sec "sandbox: cô lập từng lần chạy (H10)"
P=$(req GET /sandbox/probe "$AT")
echo "  probe: $(echo "$P" | j 'json.dumps({k:d[k] for k in ("runtime","available_runtimes","gvisor","kernel")})')"
RT_EXPECT=$(docker info --format '{{json .Runtimes}}' | grep -q '"runsc"' && echo runsc || echo runc)
is "$(echo "$P" | j 'd["runtime"]')" "$RT_EXPECT" "runtime sandbox khớp docker info (gVisor: $( [ $RT_EXPECT = runsc ] && echo có || echo không có trên máy này ))"
is "$(echo "$P" | j '"{network_mode} {read_only_rootfs} {cap_drop} {user} {pids_limit} {memory}".format(**d["container"])')" "none True ['ALL'] 65534:65534 64 134217728" "container sandbox: network none, rootfs ro, cap_drop ALL, user 65534, pids 64, 128 MiB"
is "$(run 'print(sum(range(1, 101)))' | j 'd["result"]["stdout"].strip()+" "+str(d["result"]["exit_code"])')" "5050 0" "tính đúng: sum(1..100)"
is "$(run 'import os; print(os.getuid(), os.getgid())' | j 'd["result"]["stdout"].strip()')" "65534 65534" "chạy bằng uid/gid 65534"
is "$(run "import socket
try: socket.create_connection(('1.1.1.1',53),3); print('open')
except OSError as e: print('blocked', type(e).__name__)" | j 'd["result"]["stdout"].split()[0]')" blocked "không có mạng (connect 1.1.1.1)"
r=$(run "import urllib.request; urllib.request.urlopen('https://example.com', timeout=5)")
is "$(echo "$r" | j 'str(d["result"]["exit_code"] != 0) + " " + str("URLError" in d["result"]["stderr"])')" "True True" "gọi mạng -> exit≠0 và stderr có lỗi thật (URLError)"
is "$(run "open('/x','w')" | j '"Read-only file system" in d["result"]["stderr"]')" True "rootfs chỉ đọc"
is "$(run "import re; s=open('/proc/self/status').read(); print(re.search(r'CapEff:\s+(\w+)',s)[1], re.search(r'NoNewPrivs:\s+(\d)',s)[1])" | j 'd["result"]["stdout"].strip()')" "0000000000000000 1" "CapEff=0 và NoNewPrivs=1"
is "$(run "print([l.split()[3] for l in open('/proc/mounts') if l.split()[1]=='/tmp'][0])" | j '",".join(x for x in d["result"]["stdout"].strip().split(",") if x in ("rw","nosuid","noexec"))')" "rw,nosuid,noexec" "/tmp tmpfs rw,nosuid,noexec"
r=$(run "import time
while True: time.sleep(0.1)")
is "$(echo "$r" | j '"{timed_out} {exit_code}".format(**d["result"]) + " " + str(d["result"]["duration_ms"] < 15000)')" "True 137 True" "vòng lặp vô hạn bị kill sau 10 s (timed_out, exit 137)"
r=$(run "b = bytearray(400 * 1024 * 1024); print(len(b))")
is "$(echo "$r" | j 'str(d["result"]["exit_code"] != 0 and d["result"]["stdout"] == "")')" True "cấp 400 MB vượt giới hạn 128 MiB -> thất bại (exit $(echo "$r" | j 'd["result"]["exit_code"]'), oom_killed=$(echo "$r" | j 'd["result"]["oom_killed"]'))"
r=$(run "import threading,time
n=0
try:
    for _ in range(500):
        threading.Thread(target=time.sleep, args=(5,), daemon=True).start(); n+=1
except RuntimeError: pass
print(n)")
n=$(echo "$r" | j 'd["result"]["stdout"].strip()')
[ -n "$n" ] && [ "$n" -lt 64 ] && ok "pids_limit chặn tạo luồng (dừng ở $n < 64)" || bad "pids_limit không chặn: $n"
is "$(run "print('x' * 20000)" | j 'len(d["result"]["stdout"]) <= 4100')" True "stdout bị cắt ở ~4000 ký tự"
tmpd=$(mktemp -d)
pids=()   # `wait` không đối số sẽ chờ cả tiến trình tee của exec > >(tee): phải chờ đúng PID
for i in 1 2 3; do run 'import time; time.sleep(4); print("ok")' > "$tmpd/$i" & pids+=($!); done
wait "${pids[@]}"
busy=$(cat "$tmpd"/* | grep -c 'sandbox HTTP 429' || true); rm -rf "$tmpd"
is "$busy" 1 "3 lần chạy song song: 2 chạy, 1 bị 429 (semaphore 2)"
sleep 1
is "$(docker ps -aq --filter label=vin-day28.sandbox | wc -l | xargs)" 0 "không còn container sandbox sót lại"
m=$($COMPOSE exec -T agent-api python -c "import urllib.request; print(urllib.request.urlopen('http://sandbox-runner:8000/metrics',timeout=5).read().decode())" | grep -E '^day28_sandbox_runs_total' | sed 's/^/    /')
echo "$m"; echo "$m" | grep -q 'outcome="timeout"' && ok "metric day28_sandbox_runs_total có outcome timeout" || bad "thiếu metric sandbox"

sec "metrics và log"
M=$(curl -s $API/metrics)
for n in day28_agent_chats_total day28_agent_chat_seconds_bucket day28_agent_tool_denied_total day28_agent_tool_calls_total day28_agent_login_failures_total; do
  echo "$M" | grep -q "^$n" && ok "metric $n" || bad "thiếu metric $n"
done
echo "$M" | grep -E '^day28_agent_(chats_total|tool_calls_total|tool_denied_total)' | sed 's/^/    /' | head -20
tmp=$(mktemp); $COMPOSE logs --no-color --tail 5000 agent-api sandbox-runner > "$tmp" 2>&1
leak=$(python3 - "$tmp" "$AT" "$VT" <<'EOF'
import re, sys
log = open(sys.argv[1], encoding="utf-8", errors="replace").read()
vals = {k: v for k, v in (l.split("=", 1) for l in open(".env", encoding="utf-8").read().splitlines() if "=" in l and not l.startswith("#"))
        if len(v) >= 12 and re.search("PASSWORD|TOKEN|SECRET|KEY", k)}
for i, t in enumerate(sys.argv[2:]):
    vals[f"JWT#{i}"] = t
print(" ".join(k for k, v in vals.items() if v in log) or "none", len(vals), len(log.splitlines()))
EOF
)
rm -f "$tmp"
read -r hits nv nl <<<"$leak"
[ "$hits" = none ] && ok "log agent-api + sandbox-runner ($nl dòng) không chứa giá trị nào trong $nv bí mật/JWT" || bad "lộ trong log: $hits"

sec "kết quả: $pass PASS, $fail FAIL"
[ $fail -eq 0 ]
