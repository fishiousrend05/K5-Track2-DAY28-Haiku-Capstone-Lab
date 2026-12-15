#!/usr/bin/env bash
# Đăng ký virtual key LiteLLM (giá trị cố định trong .env) nếu chưa có. Idempotent, không in khóa.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

URL="${LITELLM_URL:-http://127.0.0.1:28108}"
AUTH="Authorization: Bearer ${LITELLM_MASTER_KEY}"

# alias | biến chứa key | ngân sách USD | models (JSON)
KEYS=(
  "agent-api|LITELLM_KEY_AGENT|1.0|[\"llm\",\"embed\"]"
  "research-agent|LITELLM_KEY_RESEARCH|0.5|[\"llm\",\"embed\"]"
  "pipeline|LITELLM_KEY_PIPELINE|0.1|[\"embed\"]"
  "mcp-knowledge|LITELLM_KEY_KNOWLEDGE|0.1|[\"embed\"]"
)

for spec in "${KEYS[@]}"; do
  IFS='|' read -r alias var budget models <<<"$spec"
  key="${!var:?$var trống: chạy make init}"
  code=$(curl -s -o /dev/null -w '%{http_code}' -H "$AUTH" "$URL/key/info?key=$key")
  if [ "$code" = "200" ]; then
    echo "bootstrap-litellm: key '$alias' đã có"
    continue
  fi
  body=$(printf '{"key":"%s","key_alias":"%s","max_budget":%s,"models":%s}' "$key" "$alias" "$budget" "$models")
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "$AUTH" -H 'Content-Type: application/json' \
         -d "$body" "$URL/key/generate")
  if [ "$code" = "200" ]; then
    echo "bootstrap-litellm: tạo key '$alias' (max_budget=$budget USD)"
  else
    echo "bootstrap-litellm: tạo key '$alias' thất bại (HTTP $code)" >&2
    exit 1
  fi
done
