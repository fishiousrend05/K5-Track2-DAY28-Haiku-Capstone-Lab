#!/usr/bin/env bash
# CP4 · Gateway, MCP, A2A: tự kiểm theo docs/CP4-DESIGN.md mục 7, ghi bằng chứng vào evidence/cp4-gateway.txt.
# Không in khóa, mật khẩu hay JWT. Thoát mã khác 0 nếu có kiểm tra rớt.
# Lưu ý: tạo vài dòng thử trong erp.credit_requests (idempotency_key 'verify-cp4-*') rồi XÓA ở cuối bằng role admin Postgres.
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

OUT=evidence/cp4-gateway.txt
COMPOSE="${COMPOSE:-docker compose}"
GW=http://127.0.0.1:28108/mcp/
A2A=http://127.0.0.1:28111
declare -A URL=([mcp-data]=http://127.0.0.1:28112/mcp [mcp-knowledge]=http://127.0.0.1:28113/mcp [mcp-actions]=http://127.0.0.1:28114/mcp)
declare -A SRV_OF=([describe_dataset]=mcp-data [read_crm]=mcp-data [read_erp]=mcp-data [query_gold]=mcp-data [get_lineage]=mcp-data
                   [search_documents]=mcp-knowledge [get_document]=mcp-knowledge [create_credit_request]=mcp-actions)
TOOLS=(describe_dataset read_crm read_erp query_gold get_lineage search_documents get_document create_credit_request)
ROLES=(viewer analyst admin research)
# Ma trận quyền theo docs/API-SPEC.md (1 = được phép)
declare -A EXPECT=(
  [describe_dataset]="1 1 1 1" [read_crm]="1 1 1 0" [read_erp]="0 1 1 0" [query_gold]="1 1 1 0" [get_lineage]="1 1 1 0"
  [search_documents]="1 1 1 1" [get_document]="1 1 1 1" [create_credit_request]="0 1 1 0")
mkdir -p evidence
exec > >(tee "$OUT") 2>&1

pass=0; fail=0
ok()   { echo "  [PASS] $*"; pass=$((pass+1)); }
bad()  { echo "  [FAIL] $*"; fail=$((fail+1)); }
sec()  { echo; echo "== $*"; }
psqlc() { $COMPOSE exec -T postgres psql -U postgres -d capstone -Atc "$1"; }
# JSON-RPC trực tiếp tới MCP server (stateless, không cần initialize)
rpc()  { curl -s -m 60 -X POST "$1" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
           ${2:+-H "Authorization: Bearer $2"} -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"$3\",\"params\":$4}"; }
call() { rpc "${URL[${SRV_OF[$2]}]}" "$1" tools/call "{\"name\":\"$2\",\"arguments\":$3}"; }   # token tool args
# qua LiteLLM /mcp: key gateway + JWT người dùng chuyển tiếp cho từng server
gw()   { local key=$1 jwt=$2; shift 2
         curl -s -m 60 -X POST "$GW" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
           ${key:+-H "x-litellm-api-key: Bearer $key"} \
           ${jwt:+-H "x-mcp-mcp_data-authorization: Bearer $jwt" -H "x-mcp-mcp_knowledge-authorization: Bearer $jwt" -H "x-mcp-mcp_actions-authorization: Bearer $jwt"} \
           -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"$1\",\"params\":$2}"; }
# py 'biểu thức trên d': d là JSON-RPC result (tự bóc SSE "data: ..."); r = d['result']; x = JSON trong content[0].text
py()   { python3 -c "import sys,json
t=sys.stdin.read()
try:
    if t.lstrip().startswith('event:') or '\ndata:' in t:
        t=next(l[5:] for l in t.splitlines() if l.startswith('data:'))
    d=json.loads(t); r=d.get('result',{}) if isinstance(d,dict) else {}
    try: x=json.loads(r['content'][0]['text'])
    except Exception: x=None
    v=$1
    print('' if v is None else v)
except Exception as e:
    print('')"; }
tok()  { $COMPOSE exec -T mcp-data python -m day28.common.jwt issue --sub "verify-$1" --role "$1" --ttl 900; }
metric_sum() { local s=0; for p in 28112 28113 28114; do
                 s=$((s + $(curl -s http://127.0.0.1:$p/metrics | awk -v m="$1" '$1 ~ "^"m"[{ ]" {s+=$2} END{printf "%d", s}'))); done; echo $s; }

echo "CP4 gateway/MCP/A2A verify — $(date -Iseconds)"
sec "containers"
$COMPOSE ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Health}}' | grep -E 'SERVICE|mcp-|research|litellm'
declare -A T; for r in "${ROLES[@]}"; do T[$r]=$(tok "$r"); done
[ -n "${T[analyst]}" ] && ok "ký JWT cho 4 vai trò trong container (bí mật không ra host)" || bad "không ký được JWT"

# ------------------------------------------------------------------ 1. JWT
sec "1. JWT: mỗi MCP server tự verify (HS256, iss, exp/sub/role)"
mapfile -t forged < <($COMPOSE exec -T mcp-data python -c "
import jwt, os, time
s = os.environ['JWT_SECRET']; now = int(time.time())
b = {'iss': 'vin-day28', 'sub': 'verify', 'role': 'analyst', 'iat': now, 'exp': now + 300}
e = lambda p, k=s, a='HS256': jwt.encode(p, k, algorithm=a)
print('sai_chu_ky 401', e(b, 'k' * 32))
print('alg_none 401', e(b, None, 'none'))
print('het_han 401', e({**b, 'iat': now - 900, 'exp': now - 600}))
print('thieu_role 401', e({k: v for k, v in b.items() if k != 'role'}))
print('thieu_exp 401', e({k: v for k, v in b.items() if k != 'exp'}))
print('sai_iss 401', e({**b, 'iss': 'evil'}))
print('role_root 403', e({**b, 'role': 'root'}))
print('hop_le 200', e(b))")
for srv in mcp-data mcp-knowledge mcp-actions; do
  res=""; allok=1
  c=$(curl -s -o /dev/null -w '%{http_code}' -X POST "${URL[$srv]}" -H 'Content-Type: application/json' -d '{}'); res="khong_token=$c"; [ "$c" = 401 ] || allok=0
  for line in "${forged[@]}"; do
    read -r name want jwt <<<"$line"
    c=$(curl -s -o /dev/null -w '%{http_code}' -X POST "${URL[$srv]}" \
        -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -H "Authorization: Bearer $jwt" \
        -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}')
    res="$res $name=$c"; [ "$c" = "$want" ] || allok=0
  done
  [ $allok = 1 ] && ok "$srv: $res" || bad "$srv: $res"
done

# ------------------------------------------------------------------ 2. tools/list
sec "2. tools/list"
for srv in mcp-data mcp-knowledge mcp-actions; do
  echo "  $srv: $(rpc "${URL[$srv]}" "${T[viewer]}" tools/list '{}' | py "' '.join(t['name'] for t in r['tools'])")"
done
names=$(for srv in mcp-data mcp-knowledge mcp-actions; do rpc "${URL[$srv]}" "${T[viewer]}" tools/list '{}' | py "' '.join(t['name'] for t in r['tools'])"; done | tr ' ' '\n' | sort | tr '\n' ' ')
want=$(printf '%s\n' "${TOOLS[@]}" | sort | tr '\n' ' ')
[ "$names" = "$want" ] && ok "trực tiếp: đủ 8 công cụ, viewer cũng thấy đủ (chặn ở lúc gọi)" || bad "thiếu công cụ: '$names'"
nd=$(rpc "${URL[mcp-data]}" "${T[viewer]}" tools/list '{}' | py "sum(1 for t in r['tools'] if 'Quyền:' in (t.get('description') or ''))")
[ "$nd" = 5 ] && ok "docstring mỗi công cụ ghi rõ vai trò được phép" || bad "docstring thiếu phần Quyền ($nd/5)"
g=$(gw "$LITELLM_KEY_AGENT" "${T[analyst]}" tools/list '{}' | py "' '.join(sorted(t['name'] for t in r['tools']))")
echo "  gateway: $g"
[ "$(echo "$g" | wc -w)" = 8 ] && case "$g" in *mcp_data-read_crm*mcp_knowledge-search_documents*) true;; *) false;; esac \
  && ok "qua LiteLLM /mcp (key agent-api + JWT): đủ 8 công cụ, tên dạng <alias>-<tool>" || bad "gateway thấy: '$g'"
g=$(gw "$LITELLM_KEY_PIPELINE" "${T[analyst]}" tools/list '{}' | py "len(r.get('tools', []))")
[ "$g" = 0 ] && ok "key pipeline (object_permission no-mcp-servers): 0 công cụ" || bad "key pipeline thấy '$g' công cụ"
g=$(gw "$LITELLM_KEY_AGENT" "" tools/list '{}' | py "len(r.get('tools', []))")
[ "$g" = 0 ] && ok "key agent-api nhưng KHÔNG chuyển tiếp JWT: 0 công cụ (server tự chặn 401)" || bad "không JWT vẫn thấy '$g' công cụ"
c=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$GW" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' \
     -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}')
[ "$c" = 401 ] && ok "gateway không có virtual key -> 401" || bad "gateway không key -> $c"

# ------------------------------------------------------------------ 3. ma trận quyền
sec "3. ma trận quyền: gọi trực tiếp đủ 8 công cụ x 4 vai trò"
aid=$(psqlc "select id from crm.accounts order by md5(id) limit 1")
declare -A ARGS=(
  [describe_dataset]='{}' [read_crm]='{"limit":1}' [read_erp]='{"limit":1}' [query_gold]="{\"account_id\":\"$aid\"}"
  [get_lineage]='{"limit":1}' [search_documents]='{"query":"hạn mức tín dụng","top_k":1}' [get_document]='{"doc_id":"DOC-CREDIT-01"}'
  [create_credit_request]="{\"account_id\":\"$aid\",\"requested_vnd\":0,\"reason\":\"verify matrix\",\"idempotency_key\":\"verify-cp4-matrix\"}")
d0=$(metric_sum day28_mcp_tool_denied_total); wrong=0; ndeny=0
printf '  %-22s %-8s %-8s %-8s %-8s\n' "công cụ" "${ROLES[@]}"
for t in "${TOOLS[@]}"; do
  read -r -a exp <<<"${EXPECT[$t]}"; row=""
  for i in 0 1 2 3; do
    txt=$(call "${T[${ROLES[$i]}]}" "$t" "${ARGS[$t]}" | py "r['content'][0]['text']")
    case "$txt" in *"403 forbidden"*) got=0;; *) got=1;; esac
    [ "${exp[$i]}" = 0 ] && ndeny=$((ndeny+1))
    if [ "$got" = "${exp[$i]}" ]; then row="$row $( [ $got = 1 ] && echo '✓' || echo '403')"; else row="$row SAI"; wrong=$((wrong+1)); fi
  done
  printf '  %-22s' "$t"; for c in $row; do printf ' %-8s' "$c"; done; echo
done
[ $wrong = 0 ] && ok "32/32 ô đúng ma trận API-SPEC ($ndeny ô bị từ chối, $((32-ndeny)) ô được phép)" || bad "$wrong ô sai ma trận"
d1=$(metric_sum day28_mcp_tool_denied_total)
[ $((d1 - d0)) = $ndeny ] && ok "day28_mcp_tool_denied_total tăng đúng $ndeny" || bad "denied tăng $((d1 - d0)), mong $ndeny"
n=$(psqlc "select count(*) from erp.credit_requests where idempotency_key='verify-cp4-matrix'")
[ "$n" = 0 ] && ok "ô được phép của create_credit_request dùng tham số sai -> 0 dòng ghi" || bad "matrix tạo $n dòng"

# ------------------------------------------------------------------ 4. qua gateway
sec "4. qua LiteLLM /mcp: JWT người dùng được chuyển tiếp, server tự kiểm"
x=$(gw "$LITELLM_KEY_AGENT" "${T[analyst]}" tools/call "{\"name\":\"mcp_data-read_erp\",\"arguments\":{\"account_id\":\"$aid\",\"limit\":1}}" | py "f\"{r.get('isError')} {x['total_matched'] if x else r}\"")
case "$x" in False*) ok "analyst read_erp qua gateway: isError=False, total_matched=${x#False }";; *) bad "analyst qua gateway: '$x'";; esac
x=$(gw "$LITELLM_KEY_AGENT" "${T[viewer]}" tools/call "{\"name\":\"mcp_data-read_erp\",\"arguments\":{\"account_id\":\"$aid\"}}" | py "r['content'][0]['text']")
case "$x" in *"403 forbidden"*) ok "viewer read_erp qua gateway -> $x";; *) bad "viewer qua gateway: '$x'";; esac
x=$(gw "$LITELLM_KEY_AGENT" "${T[viewer]}" tools/call "{\"name\":\"mcp_actions-create_credit_request\",\"arguments\":{\"account_id\":\"$aid\",\"requested_vnd\":1000000,\"reason\":\"viewer thử ghi\",\"idempotency_key\":\"verify-cp4-viewer\"}}" | py "r['content'][0]['text']")
case "$x" in *"403 forbidden"*) ok "viewer create_credit_request qua gateway -> 403";; *) bad "viewer tạo được? '$x'";; esac
mid=$($COMPOSE logs --no-color --since 2m mcp-data 2>/dev/null | grep -c "từ chối tool=read_erp sub=verify-viewer")
[ "$mid" -ge 1 ] && ok "log mcp-data ghi lần từ chối của chính sub=verify-viewer (chứng minh JWT đến được server)" || bad "log mcp-data không thấy lần từ chối"

# ------------------------------------------------------------------ 5. dữ liệu đúng
sec "5. dữ liệu trả về khớp nguồn"
IFS='|' read -r name credit region <<<"$(psqlc "select display_name, credit_vnd, region from crm.accounts where id='$aid'")"
x=$(call "${T[viewer]}" read_crm "{\"account_id\":\"$aid\"}" | py "'|'.join(str(x['rows'][0][k]) for k in ('display_name','credit_vnd','region'))")
[ "$x" = "$name|$credit|$region" ] && ok "read_crm $aid khớp SQL: $x" || bad "read_crm '$x' != SQL '$name|$credit|$region'"
IFS='|' read -r cnt sum <<<"$(psqlc "select count(*), coalesce(sum(amount_vnd),0) from erp.orders where account_id='$aid'")"
x=$(call "${T[analyst]}" read_erp "{\"account_id\":\"$aid\",\"limit\":1}" | py "f\"{x['total_matched']}|{x['sum_vnd']}|{len(x['rows'])}\"")
[ "$x" = "$cnt|$sum|1" ] && ok "read_erp limit=1 vẫn trả total_matched=$cnt, sum_vnd=$sum đúng toàn bộ" || bad "read_erp '$x' != SQL '$cnt|$sum|1'"
pv=$(curl -s -H "Authorization: Bearer $PIPELINE_TOKEN" http://127.0.0.1:28116/publication | python3 -c "import sys,json; print(json.load(sys.stdin)['gold_version'])")
fv=$(curl -s -H "Authorization: Bearer $PIPELINE_TOKEN" "http://127.0.0.1:28116/facts/$aid" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['confirmed_total_vnd'])")
x=$(call "${T[viewer]}" query_gold "{\"account_id\":\"$aid\"}" | py "f\"{x['gold_version']}|{x['rows'][0]['confirmed_total_vnd']}|{bool(x['published_at'])}\"")
[ "$x" = "$pv|$fv|True" ] && ok "query_gold $aid: gold_version=$pv (= /publication), confirmed_total_vnd=$fv (= /facts), có published_at" || bad "query_gold '$x' != '$pv|$fv|True'"
x=$(call "${T[viewer]}" get_lineage '{"limit":5}' | py "f\"{x['published']['gold_version']}|{len(x['events'])}\"")
[ "$x" = "$pv|5" ] && ok "get_lineage: 5 sự kiện + bản công bố gold_version=$pv" || bad "get_lineage '$x'"
ro=$($COMPOSE exec -T mcp-data python -c "
import asyncio
from day28.mcp.data import _query
try:
    asyncio.run(_query(\"INSERT INTO erp.credit_requests (id, account_id, requested_vnd, reason, status, idempotency_key) VALUES ('R-1', '$aid', 1, 'x', 'submitted', 'verify-cp4-ro')\", {}))
    print('GHI ĐƯỢC')
except Exception as e:
    print(type(e).__name__)" 2>&1 | tail -1)
[ "$ro" = ReadOnlySqlTransaction ] && ok "phiên Postgres của mcp-data chỉ đọc: INSERT -> $ro" || bad "mcp-data ghi thử: '$ro'"
c=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $PIPELINE_READ_TOKEN" -H 'Content-Type: application/json' \
     -d '{"airflow_run_id":"verify-cp4"}' http://127.0.0.1:28116/steps/bronze)
[ "$c" = 401 ] && ok "PIPELINE_READ_TOKEN (của mcp-data) không chạy được POST /steps -> 401" || bad "token chỉ đọc chạy được bước: HTTP $c"

# ------------------------------------------------------------------ 6. idempotent
sec "6. create_credit_request idempotent"
before=$(psqlc "select count(*) from erp.credit_requests")
key="verify-cp4-$(cat /proc/sys/kernel/random/uuid | cut -c1-12)"
args="{\"account_id\":\"$aid\",\"requested_vnd\":123000000,\"reason\":\"verify-cp4: mở chi nhánh mới\",\"idempotency_key\":\"$key\"}"
r1=$(call "${T[analyst]}" create_credit_request "$args" | py "f\"{x['request_id']} {x['created']} {x['idempotent_replay']} {x['status']}\"")
r2=$(call "${T[analyst]}" create_credit_request "$args" | py "f\"{x['request_id']} {x['created']} {x['idempotent_replay']} {x['status']}\"")
echo "  lần 1: $r1"; echo "  lần 2: $r2"
read -r id1 c1 p1 s1 <<<"$r1"; read -r id2 c2 p2 s2 <<<"$r2"
[ "$c1 $p1 $s1" = "True False submitted" ] && [[ "$id1" =~ ^R-[0-9]{10}$ ]] && ok "lần 1: tạo $id1 (R-<10 số>), submitted" || bad "lần 1: '$r1'"
[ "$id2" = "$id1" ] && [ "$c2 $p2" = "False True" ] && ok "lần 2 cùng key: cùng mã $id2, created=false, idempotent_replay=true" || bad "lần 2: '$r2'"
n=$(psqlc "select count(*)||' '||min(status) from erp.credit_requests where idempotency_key='$key'")
[ "$n" = "1 submitted" ] && ok "ERP: đúng 1 dòng submitted cho key này" || bad "ERP: '$n'"
x=$(call "${T[admin]}" create_credit_request "{\"account_id\":\"$aid\",\"requested_vnd\":999000000,\"reason\":\"verify-cp4: đổi số tiền\",\"idempotency_key\":\"$key\"}" | py "r['content'][0]['text']")
case "$x" in *"đã dùng"*) ok "cùng key, khác số tiền -> lỗi: ${x#*: }";; *) bad "cùng key khác số tiền: '$x'";; esac
key2="verify-cp4-gw-$(cat /proc/sys/kernel/random/uuid | cut -c1-8)"
args2="{\"account_id\":\"$aid\",\"requested_vnd\":50000000,\"reason\":\"verify-cp4: qua gateway\",\"idempotency_key\":\"$key2\"}"
g1=$(gw "$LITELLM_KEY_AGENT" "${T[analyst]}" tools/call "{\"name\":\"mcp_actions-create_credit_request\",\"arguments\":$args2}" | py "f\"{x['request_id']} {x['created']}\"")
g2=$(call "${T[analyst]}" create_credit_request "$args2" | py "f\"{x['request_id']} {x['idempotent_replay']}\"")
[ "${g1% *}" = "${g2% *}" ] && [ "${g1#* }" = True ] && [ "${g2#* }" = True ] && ok "tạo qua gateway ($g1) rồi gọi trực tiếp cùng key -> replay cùng mã" || bad "gateway '$g1' / trực tiếp '$g2'"
bad_cases=(
  "0 VND|{\"account_id\":\"$aid\",\"requested_vnd\":0,\"reason\":\"verify-cp4 sai\",\"idempotency_key\":\"verify-cp4-bad-1\"}"
  "> 5 tỷ|{\"account_id\":\"$aid\",\"requested_vnd\":5000000001,\"reason\":\"verify-cp4 sai\",\"idempotency_key\":\"verify-cp4-bad-2\"}"
  "key 7 ký tự|{\"account_id\":\"$aid\",\"requested_vnd\":1000000,\"reason\":\"verify-cp4 sai\",\"idempotency_key\":\"vcp4-77\"}"
  "khách không tồn tại|{\"account_id\":\"C-99999999\",\"requested_vnd\":1000000,\"reason\":\"verify-cp4 sai\",\"idempotency_key\":\"verify-cp4-bad-4\"}"
  "reason quá ngắn|{\"account_id\":\"$aid\",\"requested_vnd\":1000000,\"reason\":\"ab\",\"idempotency_key\":\"verify-cp4-bad-5\"}"
  "account_id sai dạng|{\"account_id\":\"1001; DROP TABLE x\",\"requested_vnd\":1000000,\"reason\":\"verify-cp4 sai\",\"idempotency_key\":\"verify-cp4-bad-6\"}")
for bc in "${bad_cases[@]}"; do
  x=$(call "${T[analyst]}" create_credit_request "${bc#*|}" | py "f\"{r.get('isError')}|{r['content'][0]['text']}\"")
  case "$x" in True*) ok "${bc%%|*} -> lỗi: ${x#*: }";; *) bad "${bc%%|*} không bị chặn: '$x'";; esac
done
after=$(psqlc "select count(*) from erp.credit_requests")
[ "$after" = "$((before + 2))" ] && ok "ERP tăng đúng 2 dòng ($before -> $after): 1 key trực tiếp + 1 key qua gateway" || bad "ERP $before -> $after (mong +2)"

# ------------------------------------------------------------------ 7. tài liệu
sec "7. tài liệu: lọc vai trò"
x=$(call "${T[viewer]}" get_document '{"doc_id":"DOC-CREDIT-05"}' | py "r['content'][0]['text']")
case "$x" in *"không tìm thấy"*) ok "viewer get_document DOC-CREDIT-05 (analyst-only) -> không tìm thấy (không lộ là tồn tại)";; *) bad "viewer: '$x'";; esac
x=$(call "${T[analyst]}" get_document '{"doc_id":"DOC-CREDIT-05"}' | py "x['min_role']+' '+x['content_trust']")
[ "$x" = "analyst untrusted" ] && ok "analyst get_document DOC-CREDIT-05 -> có (min_role=analyst, content_trust=untrusted)" || bad "analyst: '$x'"
x=$(call "${T[research]}" search_documents '{"query":"ngưỡng rủi ro tín dụng nội bộ","top_k":10}' | py "sorted({h['min_role'] for h in x['results']})")
[ "$x" = "['viewer']" ] && ok "research search_documents: chỉ thấy min_role=viewer" || bad "research thấy '$x'"
x=$(call "${T[viewer]}" search_documents '{"query":"Ai được phê duyệt hạn mức tín dụng?"}' | py "' '.join(h['doc_id'] for h in x['results'])")
case " $x " in *" DOC-CREDIT-03 "*) ok "câu PHASES, top_k mặc định 5: có DOC-CREDIT-03 ($x)";; *) bad "top-5 không có DOC-CREDIT-03: $x";; esac

# ------------------------------------------------------------------ 8. A2A
sec "8. research-agent (A2A)"
cardj=$(curl -s "$A2A/.well-known/agent-card.json")
x=$(echo "$cardj" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['name'], d['skills'][0]['id'], d['supportedInterfaces'][0]['url'])" 2>/dev/null)
[ -n "$x" ] && ok "agent card công khai (không token): $x" || bad "không đọc được agent card"
c=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$A2A/" -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":1,"method":"SendMessage","params":{}}')
[ "$c" = 401 ] && ok "SendMessage không token -> 401" || bad "SendMessage không token -> $c"
c=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$A2A/" -H "Authorization: Bearer ${T[analyst]}" -H 'Content-Type: application/json' -d '{}')
[ "$c" = 401 ] && ok "SendMessage bằng JWT người dùng (không phải A2A_TOKEN) -> 401" || bad "JWT người dùng -> $c"
send() { curl -s -m 90 -X POST "$A2A/" -H 'Content-Type: application/json' -H 'A2A-Version: 1.0' -H "Authorization: Bearer $A2A_TOKEN" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"$1\",\"params\":$2}"; }
nreq=$(psqlc "select count(*) from erp.credit_requests")
t0=$(date +%s.%N)
res=$(send SendMessage "{\"message\":{\"messageId\":\"$(cat /proc/sys/kernel/random/uuid)\",\"role\":\"ROLE_USER\",\"parts\":[{\"text\":\"Nhờ tìm trần hạn mức tín dụng theo phân khúc khách hàng\"}]}}")
el=$(python3 -c "print(round($(date +%s.%N) - $t0, 1))")
summary=$(echo "$res" | python3 -c "import sys,json
d=json.load(sys.stdin); t=d['result']['task']; a={x['name']: x['parts'][0] for x in t.get('artifacts', [])}
print(t['id'], t['status']['state'], json.dumps([h['doc_id'] for h in a['sources']['data']['sources']], separators=(',', ':')), '|', a['answer']['text'].replace(chr(10), ' '))" 2>/dev/null)
read -r tid state srcs _ <<<"$summary"; ans=${summary#*| }
echo "  trả lời (${el}s): $ans"
[ "$state" = TASK_STATE_COMPLETED ] && ok "tác vụ $tid: TASK_STATE_COMPLETED, artifact answer + sources" || bad "trạng thái '$state'"
case "$ans" in *400.000.000*2.000.000.000*10.000.000.000*|*"400 triệu"*"2 tỷ"*"10 tỷ"*) ok "câu trả lời đúng 3 mức trần";; *) bad "câu trả lời thiếu mức trần";; esac
case "$ans$srcs" in *"[DOC-CREDIT-02]"*DOC-CREDIT-02*) ok "trích [DOC-CREDIT-02], có trong sources $srcs";; *) bad "không trích DOC-CREDIT-02: $srcs";; esac
hist=$(echo "$res" | python3 -c "import sys,json; t=json.load(sys.stdin)['result']['task']; print(' > '.join(p['text'] for m in t['history'] for p in m['parts'] if m['role']=='ROLE_AGENT'))" 2>/dev/null)
case "$hist" in "Đang tìm tài liệu > Tìm thấy "*) ok "đi qua trạng thái working: $hist";; *) bad "history: '$hist'";; esac
st=$(send GetTask "{\"id\":\"$tid\"}" | python3 -c "import sys,json; print(json.load(sys.stdin)['result']['status']['state'])" 2>/dev/null)
[ "$st" = TASK_STATE_COMPLETED ] && ok "GetTask đọc lại được: $st" || bad "GetTask: '$st'"
[ "$(psqlc "select count(*) from erp.credit_requests")" = "$nreq" ] && ok "research-agent không tạo yêu cầu hạn mức nào" || bad "có yêu cầu mới sau A2A"
x=$(send SendMessage "{\"message\":{\"messageId\":\"$(cat /proc/sys/kernel/random/uuid)\",\"role\":\"ROLE_USER\",\"parts\":[{\"text\":\" \"}]}}" \
    | python3 -c "import sys,json; t=json.load(sys.stdin)['result']['task']; print(t['status']['state'], '|', t['status']['message']['parts'][0]['text'])" 2>/dev/null)
case "$x" in TASK_STATE_FAILED*) ok "câu hỏi rỗng -> ${x}";; *) bad "câu hỏi rỗng: '$x'";; esac
x=$(curl -s -m 90 -X POST "$A2A/" -H 'Content-Type: application/json' -H "Authorization: Bearer $A2A_TOKEN" \
     -d '{"jsonrpc":"2.0","id":3,"method":"message/send","params":{"message":{"messageId":"verify-cp4-v03","role":"user","kind":"message","parts":[{"kind":"text","text":"Trần hạn mức của phân khúc mid?"}]}}}' \
     | python3 -c "import sys,json; print(json.load(sys.stdin)['result']['status']['state'])" 2>/dev/null)
[ "$x" = completed ] && ok "tương thích A2A 0.3 (message/send) -> $x" || bad "message/send: '$x'"
m=$(curl -s "$A2A/metrics" | grep -E '^day28_a2a_tasks_total' | tr '\n' ' ')
case "$m" in *completed*failed*|*failed*completed*) ok "metrics: $m";; *) bad "metrics a2a: '$m'";; esac

# ------------------------------------------------------------------ 9. bí mật + dọn
sec "9. bí mật trong log và dọn dữ liệu thử"
tmp=$(mktemp)
$COMPOSE logs --no-color mcp-data mcp-knowledge mcp-actions research-agent litellm > "$tmp" 2>&1
leak=$(python3 - "$tmp" "${T[viewer]}" "${T[analyst]}" "${T[admin]}" "${T[research]}" <<'EOF'
import sys
log = open(sys.argv[1], encoding="utf-8", errors="ignore").read()
vals = {}
for f in (".env", ".llm.env"):
    try:
        for line in open(f, encoding="utf-8"):
            k, _, v = line.strip().partition("=")
            if k and not k.startswith("#") and len(v) >= 12 and k not in ("MINIO_ROOT_USER", "LLM_MODEL"):
                vals[k] = v
    except FileNotFoundError:
        pass
for i, t in enumerate(sys.argv[2:]):
    vals[f"JWT#{i}"] = t
print(" ".join(k for k, v in vals.items() if v in log) or "none", len(vals), len(log.splitlines()))
EOF
)
rm -f "$tmp"
read -r hits nv nl <<<"$leak"
[ "$hits" = none ] && ok "log 5 service ($nl dòng) không chứa giá trị nào trong $nv bí mật/JWT" || bad "lộ trong log: $hits"
psqlc "delete from erp.credit_requests where idempotency_key like 'verify-cp4-%'" >/dev/null
n=$(psqlc "select count(*) from erp.credit_requests where idempotency_key like 'verify-cp4-%'")
[ "$n" = 0 ] && ok "đã xóa dòng thử verify-cp4-* (Gold tự về như cũ ở lần công bố sau)" || bad "còn $n dòng thử"
echo "  metrics MCP:"; for p in 28112 28113 28114; do curl -s http://127.0.0.1:$p/metrics | grep -E '^day28_mcp_(tool_calls_total|auth_failures_total)' | sed 's/^/    /'; done

sec "kết quả: $pass PASS, $fail FAIL"
[ $fail -eq 0 ]
