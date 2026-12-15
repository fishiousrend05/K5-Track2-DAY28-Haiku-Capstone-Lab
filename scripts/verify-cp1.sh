#!/usr/bin/env bash
# CP1 · Core: tự kiểm theo guides/PHASES.md, ghi bằng chứng vào evidence/cp1-core.txt.
# Không in khóa/mật khẩu. Thoát mã khác 0 nếu có kiểm tra rớt.
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

OUT=evidence/cp1-core.txt
COMPOSE="${COMPOSE:-docker compose}"
LITELLM=http://127.0.0.1:28108
QDRANT=http://127.0.0.1:28107
mkdir -p evidence
exec > >(tee "$OUT") 2>&1

pass=0; fail=0
ok()   { echo "  [PASS] $*"; pass=$((pass+1)); }
bad()  { echo "  [FAIL] $*"; fail=$((fail+1)); }
sec()  { echo; echo "== $*"; }
json() { python3 -c "import sys,json; d=json.load(sys.stdin); print($1)"; }
psqlc() { $COMPOSE exec -T postgres psql -U postgres -d "${2:-capstone}" -Atc "$1"; }

echo "CP1 core verify — $(date -Iseconds)"
echo "host: $(uname -srm) | docker: $(docker version --format '{{.Server.Version}}' 2>/dev/null)"
sec "containers"
$COMPOSE ps --format 'table {{.Service}}\t{{.Image}}\t{{.State}}\t{{.Health}}\t{{.Ports}}'

# ------------------------------------------------------------------ postgres
sec "postgres"
r=$($COMPOSE exec -T postgres pg_isready -h 127.0.0.1 -U postgres -d capstone) && ok "pg_isready: $r" || bad "pg_isready: $r"
psqlc '\dx' | grep -q '^vector|' && ok "\\dx có vector ($(psqlc "select extversion from pg_extension where extname='vector'"))" || bad "\\dx thiếu vector"
w=$(psqlc 'show wal_level'); [ "$w" = logical ] && ok "wal_level=$w" || bad "wal_level=$w"
echo "  databases: $(psqlc "select string_agg(datname, ',' order by datname) from pg_database where not datistemplate")"
echo "  roles:     $(psqlc "select string_agg(rolname || case when rolreplication then '(repl)' else '' end, ',' order by rolname) from pg_roles where rolname !~ '^pg_' and rolname <> 'postgres'")"
echo "  tables:    $(psqlc "select string_agg(schemaname||'.'||tablename, ',' order by schemaname||'.'||tablename) from pg_tables where schemaname in ('crm','erp','serving')")"
p=$(psqlc "select string_agg(schemaname||'.'||tablename, ',' order by schemaname||'.'||tablename) from pg_publication_tables where pubname='day28_publication'")
[ "$p" = "crm.accounts,erp.credit_requests,erp.orders" ] && ok "publication day28_publication: $p" || bad "publication: '$p'"
# agent_app chỉ được INSERT credit_requests, không UPDATE/DELETE
g=$(psqlc "select has_table_privilege('agent_app','erp.credit_requests','INSERT')::text||','||has_table_privilege('agent_app','erp.credit_requests','UPDATE')::text||','||has_table_privilege('agent_app','crm.accounts','UPDATE')::text")
[ "$g" = "true,false,false" ] && ok "agent_app: INSERT credit_requests, không UPDATE" || bad "quyền agent_app: $g"

# ------------------------------------------------------------------ minio
sec "minio"
b=$($COMPOSE exec -T minio sh -c 'mc alias set v http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null && mc ls v' 2>&1 | awk '{print $NF}' | tr -d / | sort | tr '\n' ' ')
for want in artifacts lake langfuse; do
  case " $b " in *" $want "*) ok "bucket $want";; *) bad "thiếu bucket $want (có: $b)";; esac
done

# ------------------------------------------------------------------ qdrant
sec "qdrant"
c=$(curl -s -o /dev/null -w '%{http_code}' "$QDRANT/collections")
[ "$c" = 401 ] || [ "$c" = 403 ] && ok "không có api-key -> $c" || bad "không có api-key -> $c (phải 401)"
c=$(curl -s -o /dev/null -w '%{http_code}' -H "api-key: $QDRANT_API_KEY" "$QDRANT/collections")
[ "$c" = 200 ] && ok "có api-key -> 200" || bad "có api-key -> $c"

# ------------------------------------------------------------------ litellm
sec "litellm"
c=$(curl -s -o /dev/null -w '%{http_code}' "$LITELLM/health/liveliness")
[ "$c" = 200 ] && ok "/health/liveliness -> 200" || bad "/health/liveliness -> $c"
c=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer sk-wrong-key-000" "$LITELLM/v1/models")
[ "$c" = 401 ] && ok "key sai -> 401" || bad "key sai -> $c (phải 401)"

AK="Authorization: Bearer $LITELLM_KEY_AGENT"
models=$(curl -s -H "$AK" "$LITELLM/v1/models" | json "','.join(sorted(m['id'] for m in d['data']))" 2>/dev/null)
echo "  models (key agent-api): $models"

resp=$(curl -s -m 90 -H "$AK" -H 'Content-Type: application/json' "$LITELLM/v1/chat/completions" \
  -d '{"model":"llm","max_tokens":200,"messages":[{"role":"user","content":"Trả lời đúng một câu tiếng Việt: thủ đô của Việt Nam là gì?"}]}')
ans=$(printf '%s' "$resp" | json "d['choices'][0]['message']['content'].strip()" 2>/dev/null)
upstream=$(printf '%s' "$resp" | json "d.get('model','?')" 2>/dev/null)
[ -n "$ans" ] && ok "chat qua alias llm (upstream=$upstream): $ans" \
  || bad "chat qua alias llm lỗi: $(printf '%s' "$resp" | head -c 300)"

resp=$(curl -s -m 60 -H "$AK" -H 'Content-Type: application/json' "$LITELLM/v1/embeddings" \
  -d '{"model":"embed","input":["Ai được phê duyệt hạn mức tín dụng?"]}')
dim=$(printf '%s' "$resp" | json "len(d['data'][0]['embedding'])" 2>/dev/null)
[ "$dim" = 384 ] && ok "embed qua alias embed -> $dim chiều" || bad "embed -> '$dim' (phải 384): $(printf '%s' "$resp" | head -c 300)"

# spend log ghi theo lô (~1 phút): thử lại tối đa 120 s
logged=""
for i in $(seq 1 24); do
  n=$(curl -s -H "Authorization: Bearer $LITELLM_MASTER_KEY" "$LITELLM/spend/logs?api_key=$LITELLM_KEY_AGENT" \
      | json "sum(1 for r in d if r.get('model_group')=='embed' or 'embed' in str(r.get('model','')))" 2>/dev/null)
  if [ -n "$n" ] && [ "$n" -gt 0 ]; then logged=$n; break; fi
  sleep 5
done
[ -n "$logged" ] && ok "spend log có $logged bản ghi embed cho key agent-api" || bad "chưa thấy spend log embed sau 120 s"
info=$(curl -s -H "Authorization: Bearer $LITELLM_MASTER_KEY" "$LITELLM/key/info?key=$LITELLM_KEY_AGENT" \
       | json "'alias=%s spend=%s max_budget=%s' % (d['info'].get('key_alias'), d['info'].get('spend'), d['info'].get('max_budget'))" 2>/dev/null)
[ -n "$info" ] && ok "virtual key: $info" || bad "không đọc được /key/info"

m=$(curl -s "$LITELLM/metrics/" | grep -c '^litellm_')
[ "${m:-0}" -gt 0 ] && ok "/metrics/ có $m dòng litellm_*" || bad "/metrics/ không có litellm_*"

# ------------------------------------------------------------------ không lộ bí mật
sec "secrets"
leak=0
for v in LLM_API_KEY; do
  val=$(grep -E "^$v=" .llm.env | cut -d= -f2-)
  [ -n "$val" ] && $COMPOSE logs --no-color 2>/dev/null | grep -qF "$val" && leak=1
done
[ $leak = 0 ] && ok "log container không chứa LLM_API_KEY" || bad "LLM_API_KEY xuất hiện trong log!"
git ls-files --error-unmatch .env .llm.env >/dev/null 2>&1 && bad ".env/.llm.env bị track trong git" || ok ".env/.llm.env không bị git track"

sec "kết quả: $pass PASS, $fail FAIL"
[ $fail -eq 0 ]
