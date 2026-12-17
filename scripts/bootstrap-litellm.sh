#!/usr/bin/env bash
# Đăng ký virtual key LiteLLM (giá trị cố định trong .env) và quyền MCP của từng key. Idempotent, không in khóa.
#   - key chưa có  -> /key/generate
#   - key đã có    -> /key/update (đồng bộ ngân sách, models, quyền MCP với khai báo dưới đây)
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

URL="${LITELLM_URL:-http://127.0.0.1:28108}"
AUTH="Authorization: Bearer ${LITELLM_MASTER_KEY}"

# alias | biến chứa key | ngân sách USD | models (JSON) | MCP server được phép (JSON)
# Chỉ agent-api đi qua gateway /mcp; research-agent gọi thẳng mcp-knowledge bằng JWT role=research.
KEYS=(
  "agent-api|LITELLM_KEY_AGENT|1.0|[\"llm\",\"embed\"]|[\"mcp_data\",\"mcp_knowledge\",\"mcp_actions\"]"
  "research-agent|LITELLM_KEY_RESEARCH|0.5|[\"llm\",\"embed\"]|[\"no-mcp-servers\"]"
  "pipeline|LITELLM_KEY_PIPELINE|0.1|[\"embed\"]|[\"no-mcp-servers\"]"
  "mcp-knowledge|LITELLM_KEY_KNOWLEDGE|0.1|[\"embed\"]|[\"no-mcp-servers\"]"
)

for spec in "${KEYS[@]}"; do
  IFS='|' read -r alias var budget models mcp <<<"$spec"
  key="${!var:?$var trống: chạy make init}"
  body=$(printf '{"key":"%s","key_alias":"%s","max_budget":%s,"models":%s,"object_permission":{"mcp_servers":%s}}' \
         "$key" "$alias" "$budget" "$models" "$mcp")
  code=$(curl -s -o /dev/null -w '%{http_code}' -H "$AUTH" "$URL/key/info?key=$key")
  if [ "$code" = "200" ]; then op=update; else op=generate; fi
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "$AUTH" -H 'Content-Type: application/json' \
         -d "$body" "$URL/key/$op")
  if [ "$code" = "200" ]; then
    echo "bootstrap-litellm: key '$alias' $op (max_budget=$budget USD, mcp=$mcp)"
  else
    echo "bootstrap-litellm: $op key '$alias' thất bại (HTTP $code)" >&2
    exit 1
  fi
done
