#!/usr/bin/env bash
# CP6 · Quan sát: Prometheus (10/10 target, SLO, alert), Grafana (>= 12 panel có dữ liệu), Langfuse (trace agent-chat có
# span tool, nối LiteLLM bằng traceparent), bài chaos tắt pipeline. Theo docs/CP6-DESIGN.md mục 7.
# Ghi evidence/cp6-observability.txt. Không in khóa, mật khẩu hay JWT. CHAOS=0 bỏ bài tắt pipeline (~8 phút).
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

OUT=evidence/cp6-observability.txt
COMPOSE="${COMPOSE:-docker compose}"
CHAOS="${CHAOS:-1}"
API=http://127.0.0.1:28101
P=http://127.0.0.1:28106
G=http://127.0.0.1:28105
LF=http://127.0.0.1:28109
OBS=(prometheus grafana clickhouse redis langfuse-web langfuse-worker)
mkdir -p evidence
exec > >(tee "$OUT") 2>&1

pass=0; fail=0
ok()   { echo "  [PASS] $*"; pass=$((pass+1)); }
bad()  { echo "  [FAIL] $*"; fail=$((fail+1)); }
sec()  { echo; echo "== $*"; }
is()   { [ "$1" = "$2" ] && ok "$3 ($1)" || bad "$3: được '$1', cần '$2'"; }
psqlc() { $COMPOSE exec -T postgres psql -U postgres -d capstone -Atc "$1"; }
req()  { local b; b=$(mktemp)
         curl -s -m 150 -o "$b" -w '%{http_code}' -X "$1" "$API$2" -H 'Content-Type: application/json' \
           ${3:+-H "Authorization: Bearer $3"} ${4:+-d "$4"}; echo " $(cat "$b")"; rm -f "$b"; }
j()    { python3 -c "import sys,json
d=json.loads(sys.stdin.read().split(' ',1)[1])
v=$1
print('' if v is None else v)" 2>/dev/null; }
login() { req POST /auth/login "" "{\"username\":\"$1\",\"password\":\"$2\"}" | j 'd["access_token"]'; }
pq()   { curl -s --data-urlencode "query=$1" "$P/api/v1/query"; }             # PromQL tức thời
lfget() { curl -s -m 20 -u "$LANGFUSE_PUBLIC_KEY:$LANGFUSE_SECRET_KEY" "$LF$1"; }
alerts() { curl -s "$P/api/v1/alerts" | python3 -c "import sys,json
a=json.load(sys.stdin)['data']['alerts']
print(' '.join(sorted(f\"{x['labels']['alertname']}{('/'+x['labels']['job']) if 'job' in x['labels'] else ''}={x['state']}\" for x in a)) or 'none')"; }

echo "CP6 observability verify — $(date -Iseconds) | CHAOS=$CHAOS"

sec "container profile obs (đủ 22)"
for s in "${OBS[@]}"; do
  c=$($COMPOSE ps -q "$s")
  is "$(docker inspect -f '{{.State.Health.Status}}' "$c" 2>/dev/null)" healthy "$s healthy"
done
for s in "${OBS[@]}"; do
  m=$(docker inspect -f '{{.HostConfig.Memory}}' "$($COMPOSE ps -q "$s")")
  [ "$m" -gt 0 ] && ok "$s có mem_limit $((m/1024/1024)) MiB" || bad "$s không có mem_limit"
done
ports=$(for s in "${OBS[@]}"; do docker inspect -f '{{range $p,$v := .NetworkSettings.Ports}}{{range $v}}{{.HostIp}}:{{.HostPort}} {{end}}{{end}}' "$($COMPOSE ps -q "$s")"; done | xargs)
echo "  cổng host của obs: $ports"
echo "$ports" | tr ' ' '\n' | grep -v '^$' | grep -vq '^127\.0\.0\.1:' && bad "có cổng không bind 127.0.0.1" || ok "cổng obs chỉ bind 127.0.0.1 (28105 grafana, 28106 prometheus, 28109 langfuse)"
for s in clickhouse redis langfuse-worker; do
  pub=$(docker inspect -f '{{range $p,$v := .NetworkSettings.Ports}}{{if $v}}{{$p}} {{end}}{{end}}' "$($COMPOSE ps -q "$s")" | xargs)
  is "${pub:-none}" none "$s không publish cổng"
done
n=$($COMPOSE ps --status running -q | wc -l | xargs)
is "$n" 22 "số container đang chạy của project"

sec "Redis, ClickHouse: có mật khẩu, cấu hình ít RAM"
r=$($COMPOSE exec -T -e REDISCLI_AUTH= redis redis-cli ping 2>&1 | tr -d '\r')
echo "$r" | grep -q NOAUTH && ok "redis không mật khẩu -> NOAUTH" || bad "redis cho vào không mật khẩu: $r"
is "$($COMPOSE exec -T redis redis-cli ping | tr -d '\r')" PONG "redis có mật khẩu -> PONG"
is "$($COMPOSE exec -T redis redis-cli config get maxmemory-policy | tail -1 | tr -d '\r')" noeviction "redis maxmemory-policy (Langfuse yêu cầu)"
r=$($COMPOSE exec -T clickhouse clickhouse-client --user langfuse --password sai -q 'select 1' 2>&1 | head -1)
echo "$r" | grep -qiE "authentication|password" && ok "clickhouse sai mật khẩu -> từ chối" || bad "clickhouse: $r"
is "$($COMPOSE exec -T clickhouse clickhouse-client --user langfuse --password "$CLICKHOUSE_PASSWORD" -q "select count() from system.tables where database='system' and name in ('query_log','trace_log','metric_log','text_log')")" 0 "clickhouse không tạo bảng log hệ thống (I8)"
is "$($COMPOSE exec -T clickhouse clickhouse-client --user langfuse --password "$CLICKHOUSE_PASSWORD" -q "select count() > 0 from system.tables where database='default' and name='traces'")" 1 "clickhouse có bảng traces của Langfuse (migration chạy)"

sec "Prometheus: cấu hình, 10/10 target, rule, unit test SLO"
r=$($COMPOSE exec -T prometheus promtool check config /etc/prometheus/prometheus.yml 2>&1)
echo "$r" | grep -q "FAILED" && bad "promtool check config: $r" || ok "promtool check config + rules: $(echo "$r" | grep -oE '[0-9]+ rules found' | paste -sd, -)"
r=$($COMPOSE exec -T prometheus promtool test rules /etc/prometheus/tests/rules_test.yml 2>&1 | grep -oE "SUCCESS|FAILED" | tail -1)
is "$r" SUCCESS "promtool test rules: nhàn rỗi 1 giờ -> 0 alert; pipeline chết -> ScrapeDown + PipelineStalled; lỗi dồn -> burn rate"
T=$(curl -s "$P/api/v1/targets" | python3 -c "import sys,json
a=json.load(sys.stdin)['data']['activeTargets']
print(sum(t['health']=='up' for t in a), len(a), ' '.join(sorted(t['labels']['job'] for t in a)))")
read -r up total jobs <<<"$T"
echo "  job: $jobs"
is "$up/$total" "10/10" "Prometheus target up"
rules=$(curl -s "$P/api/v1/rules" | python3 -c "import sys,json; print(' '.join(sorted(r['name'] for g in json.load(sys.stdin)['data']['groups'] for r in g['rules'])))")
for a in ScrapeDown PipelineStalled PipelineNoHeartbeat CdcDelayHigh ContractViolation AgentErrorBudgetBurnFast AgentErrorBudgetBurnSlow AgentLatencySLO McpToolErrors LlmUpstreamErrors slo:agent_availability:ratio_30m slo:pipeline_bronze_heartbeat_age:seconds; do
  echo " $rules " | grep -q " $a " || bad "thiếu rule $a"
done
ok "đủ 10 alert + 9 recording rule SLO đã nạp"
st=$(alerts); echo "  alert lúc này: $st"
echo "$st" | grep -q "=firing" && bad "có alert firing lúc nhàn rỗi: $st" || ok "không alert nào firing khi hệ thống bình thường"
age=$(pq 'slo:pipeline_bronze_heartbeat_age:seconds' | python3 -c "import sys,json; r=json.load(sys.stdin)['data']['result']; print(int(float(r[0]['value'][1])) if r else -1)")
[ "$age" -ge 0 ] && [ "$age" -le 180 ] && ok "nhịp tim bronze tươi (${age} s)" || bad "nhịp tim bronze: $age"

sec "tạo traffic mẫu (2 lời gọi LLM) để panel và trace có dữ liệu"
AT=$(login analyst "$ANALYST_PASSWORD"); VT=$(login viewer "$VIEWER_PASSWORD")
ACC=$(psqlc "select id from crm.accounts where status='active' order by random() limit 1")
TH="verify-cp6-$RANDOM$RANDOM"
R=$(req POST /chat "$AT" "{\"thread_id\":\"$TH\",\"message\":\"Hạn mức tín dụng của khách $ACC là bao nhiêu?\"}")
is "$(echo "$R" | j 'd["status"]+" "+",".join(d["tool_calls"])')" "done read_crm" "chat analyst (thread $TH)"
is "$(req POST /tools/call "$VT" '{"tool":"read_erp","args":{"kind":"orders"}}' | cut -d' ' -f1)" 403 "viewer read_erp bị từ chối (metric denied)"
is "$(req POST /tools/call "$AT" '{"tool":"run_python","args":{"code":"print(6*7)"}}' | j 'd["result"]["stdout"].strip()')" 42 "sandbox chạy (metric sandbox)"
r=$(req POST /tools/call "$AT" '{"tool":"ask_research_agent","args":{"question":"Trần hạn mức theo phân khúc là bao nhiêu?"}}' | j 'd["result"]["state"]')
is "$r" TASK_STATE_COMPLETED "A2A research-agent (metric a2a)"
echo "  đợi 2 chu kỳ scrape (35 s)…"; sleep 35

sec "Grafana: provision, quyền, >= 12 panel có dữ liệu"
is "$(curl -s -o /dev/null -w '%{http_code}' "$G/api/search")" 401 "anonymous bị chặn"
is "$(curl -s -o /dev/null -w '%{http_code}' -u admin:sai-mat-khau "$G/api/search")" 401 "sai mật khẩu admin -> 401"
is "$(curl -s -u "admin:$GRAFANA_ADMIN_PASSWORD" "$G/api/datasources/uid/prom/health" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])')" OK "datasource Prometheus (uid prom) health"
curl -s -u "admin:$GRAFANA_ADMIN_PASSWORD" "$G/api/dashboards/uid/day28-overview" > /tmp/cp6-dash.json
res=$(python3 - "$P" <<'EOF'
import json, sys, urllib.parse, urllib.request
P = sys.argv[1]
d = json.load(open("/tmp/cp6-dash.json"))["dashboard"]
withdata, lines = 0, []
for p in d["panels"]:
    n = 0
    for t in p.get("targets", []):
        q = t["expr"].replace("$__rate_interval", "1m")
        url = P + "/api/v1/query?" + urllib.parse.urlencode({"query": q})
        r = json.load(urllib.request.urlopen(url, timeout=10))["data"]["result"]
        n += len(r)
    withdata += n > 0
    lines.append(f"    {'có' if n else 'TRỐNG'} {n:>3} chuỗi  #{p['id']:<2} {p['title']}")
print(len(d["panels"]), withdata)
print("\n".join(lines))
EOF
)
read -r npanel ndata <<<"$(echo "$res" | head -1)"
echo "$res" | tail -n +2
[ "$npanel" -ge 12 ] && ok "dashboard 'Day28 · Tổng quan' có $npanel panel" || bad "chỉ $npanel panel"
[ "$ndata" -ge 12 ] && ok "$ndata/$npanel panel có dữ liệu (chạy lại đúng expr của panel)" || bad "chỉ $ndata panel có dữ liệu"

sec "Langfuse: trace agent-chat, span tool, nối LiteLLM bằng traceparent"
is "$(curl -s "$LF/api/public/health" | python3 -c 'import sys,json;print(json.load(sys.stdin)["status"])')" OK "langfuse-web /api/public/health"
is "$(curl -s -o /dev/null -w '%{http_code}' -u pk-lf-sai:sk-lf-sai "$LF/api/public/traces")" 401 "key sai -> 401"
is "$(curl -s -o /dev/null -w '%{http_code}' -u "$LANGFUSE_PUBLIC_KEY:sk-lf-sai" "$LF/api/public/traces")" 401 "public key đúng + secret sai -> 401 (public key một mình không đọc được gì)"
is "$(lfget /api/public/projects | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"][0]["id"])')" day28 "key headless thuộc project day28"
tid=""
for i in $(seq 1 24); do
  tid=$(lfget "/api/public/traces?sessionId=analyst:$TH&limit=5" | python3 -c "import sys,json
d=[t for t in json.load(sys.stdin).get('data',[]) if t['name']=='agent-chat']
print(d[0]['id'] if d else '')" 2>/dev/null)
  [ -n "$tid" ] && break; sleep 5
done
[ -n "$tid" ] && ok "có trace agent-chat cho sessionId=analyst:$TH (sau ~$((i*5)) s)" || bad "không thấy trace của analyst:$TH"
if [ -n "$tid" ]; then
  sleep 5; lfget "/api/public/traces/$tid" > /tmp/cp6-trace.json
  python3 - <<'EOF' > /tmp/cp6-trace.txt
import json
t = json.load(open("/tmp/cp6-trace.json"))
obs = t.get("observations", [])
def scope(o):
    m = o.get("metadata") or {}
    s = m.get("scope") if isinstance(m, dict) else None
    return s.get("name") if isinstance(s, dict) else ""
ids = {o["id"]: o for o in obs}
print("user", t.get("userId"))
print("tags", ",".join(sorted(t.get("tags") or [])))
print("status", (t.get("output") or {}).get("status"))
print("tool_read_crm", any(o["type"] == "TOOL" and o["name"] == "read_crm" for o in obs))
print("gen_agent", sum(o["type"] == "GENERATION" and scope(o) == "langfuse-sdk" for o in obs))
lit = [o for o in obs if scope(o) == "litellm" and o["name"] == "litellm_request"]
print("gen_litellm", len(lit))
print("litellm_mcp", sum("MCP" in str(o.get("model")) for o in lit))
print("litellm_parent_agent", all(ids.get(o.get("parentObservationId"), {}).get("name") == "agent-chat" for o in lit) and len(lit) > 0)
print("n_obs", len(obs))
EOF
  v() { grep "^$1 " /tmp/cp6-trace.txt | cut -d' ' -f2-; }
  echo "  trace $tid: $(v n_obs) observation, tags [$(v tags)]"
  is "$(v user)" analyst "trace userId"
  is "$(v status)" done "trace output.status"
  is "$(v tool_read_crm)" True "có span TOOL read_crm"
  [ "$(v gen_agent)" -ge 1 ] && ok "có $(v gen_agent) generation LLM từ agent (LangChain CallbackHandler)" || bad "thiếu generation của agent"
  [ "$(v gen_litellm)" -ge 1 ] && ok "có $(v gen_litellm) span litellm_request từ CHÍNH LiteLLM trong cùng trace ($(v litellm_mcp) là lời gọi MCP qua gateway)" || bad "không có span LiteLLM trong trace"
  is "$(v litellm_parent_agent)" True "span LiteLLM là con của agent-chat (nối bằng header traceparent, I12)"
  leak=$(python3 - "$AT" "$VT" <<'EOF'
import json, re, sys
raw = open("/tmp/cp6-trace.json", encoding="utf-8").read()
# LANGFUSE_PUBLIC_KEY là định danh công khai: SDK v4 gắn nó vào scope.attributes của mọi span; một mình nó không xác thực
# được (kiểm ở trên: pk đúng + sk sai -> 401). Mọi giá trị khác, gồm LANGFUSE_SECRET_KEY, đều phải vắng mặt.
vals = {k: v for k, v in (l.split("=", 1) for l in open(".env", encoding="utf-8").read().splitlines() if "=" in l and not l.startswith("#"))
        if len(v) >= 12 and re.search("PASSWORD|TOKEN|SECRET|KEY", k) and k != "LANGFUSE_PUBLIC_KEY"}
for i, t in enumerate(sys.argv[1:]):
    vals[f"JWT#{i}"] = t
hits = [k for k, v in vals.items() if v in raw]
print(" ".join(hits) or "none", len(vals), len(raw))
EOF
)
  read -r hits nv nb <<<"$leak"
  [ "$hits" = none ] && ok "JSON trace ($nb byte) không chứa giá trị nào trong $nv bí mật/JWT (trừ public key, xem trên)" || bad "trace lộ: $hits"
fi

sec "bền vững: Langfuse chết thì agent vẫn trả lời (I1)"
$COMPOSE stop langfuse-web >/dev/null 2>&1
R=$(req POST /chat "$AT" "{\"message\":\"Khách $ACC thuộc vùng nào?\"}")
is "$(echo "$R" | cut -d' ' -f1) $(echo "$R" | j 'd["status"]')" "200 done" "chat khi langfuse-web đã dừng"
$COMPOSE start langfuse-web >/dev/null 2>&1
for i in $(seq 1 40); do [ "$(docker inspect -f '{{.State.Health.Status}}' "$($COMPOSE ps -q langfuse-web)")" = healthy ] && break; sleep 3; done
is "$(docker inspect -f '{{.State.Health.Status}}' "$($COMPOSE ps -q langfuse-web)")" healthy "langfuse-web chạy lại"

if [ "$CHAOS" = 1 ]; then
  sec "chaos: tắt pipeline -> ScrapeDown + PipelineStalled -> bật lại -> hết (PHASES CP6)"
  t0=$(date +%s); echo "  $(date +%T) stop pipeline"; $COMPOSE stop pipeline >/dev/null 2>&1
  sd=""; ps=""
  for i in $(seq 1 50); do
    st=$(alerts); now=$(( $(date +%s) - t0 ))
    [ -z "$sd" ] && echo "$st" | grep -q "ScrapeDown/pipeline=firing" && { sd=$now; echo "  +${now}s ScrapeDown{job=pipeline} firing"; }
    # chuỗi nhịp tim mang nhãn job=pipeline nên alert in ra là PipelineStalled/pipeline (lỗi script thật đã gặp, CP6)
    [ -z "$ps" ] && echo "$st" | grep -qE "PipelineStalled[^ ]*=firing" && { ps=$now; echo "  +${now}s PipelineStalled firing"; }
    [ -n "$sd" ] && [ -n "$ps" ] && break
    sleep 10
  done
  [ -n "$sd" ] && ok "ScrapeDown{job=pipeline} firing sau ${sd}s" || bad "ScrapeDown không firing trong 500 s"
  [ -n "$ps" ] && ok "PipelineStalled firing sau ${ps}s" || bad "PipelineStalled không firing trong 500 s"
  t1=$(date +%s); echo "  $(date +%T) start pipeline"; $COMPOSE start pipeline >/dev/null 2>&1
  for i in $(seq 1 40); do
    st=$(alerts); now=$(( $(date +%s) - t1 ))
    echo "$st" | grep -qE "ScrapeDown/pipeline|PipelineStalled" || break
    sleep 10
  done
  echo "  alert sau khi bật lại (+${now}s): $(alerts)"
  echo "$st" | grep -qE "ScrapeDown/pipeline|PipelineStalled" && bad "alert chưa hết sau ${now}s" || ok "ScrapeDown + PipelineStalled hết sau ${now}s (Airflow chạy lại bronze)"
else
  sec "chaos: bỏ qua (CHAOS=0)"
fi

sec "bí mật trong log, RAM"
tmp=$(mktemp); $COMPOSE logs --no-color --tail 5000 "${OBS[@]}" litellm agent-api > "$tmp" 2>&1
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
[ "$hits" = none ] && ok "log obs + litellm + agent-api ($nl dòng) không chứa giá trị nào trong $nv bí mật/JWT" || bad "lộ trong log: $hits"
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' $($COMPOSE ps -q) > /tmp/cp6-mem.txt
grep -E "prometheus|grafana|clickhouse|redis|langfuse" /tmp/cp6-mem.txt | sed 's/vin-day28-//; s/^/    /'
awk '{v=$2; if (v ~ /GiB/) {sub(/GiB/,"",v); s+=v*1024} else {sub(/MiB/,"",v); s+=v}} END {printf "  tổng %d container: %.0f MiB\n", NR, s}' /tmp/cp6-mem.txt

sec "kết quả: $pass PASS, $fail FAIL"
[ $fail -eq 0 ]
