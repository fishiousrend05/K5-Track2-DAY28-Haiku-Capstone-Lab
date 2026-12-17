#!/usr/bin/env bash
# Tạo/bổ sung .env từ .env.example: chỉ điền biến ĐANG TRỐNG bằng giá trị ngẫu nhiên, không ghi đè.
# Không in giá trị bí mật ra màn hình. Idempotent.
set -euo pipefail
cd "$(dirname "$0")/.."

ENV_FILE=.env
LLM_FILE=.llm.env

rand_hex() { openssl rand -hex 16 2>/dev/null || python3 -c 'import secrets;print(secrets.token_hex(16))'; }

[ -f "$ENV_FILE" ] || { touch "$ENV_FILE"; echo "init-env: tạo $ENV_FILE"; }
chmod 600 "$ENV_FILE"

added=0
while IFS= read -r line; do
  case "$line" in ''|\#*) continue ;; esac
  key="${line%%=*}"
  default="${line#*=}"
  # đã có giá trị khác rỗng trong .env -> giữ nguyên
  if grep -qE "^${key}=.+" "$ENV_FILE"; then continue; fi
  if [ -n "$default" ]; then
    value="$default"                                   # giá trị không bí mật có sẵn trong example
  else
    case "$key" in
      LITELLM_MASTER_KEY|LITELLM_KEY_*) value="sk-$(rand_hex)" ;;   # LiteLLM yêu cầu tiền tố sk-
      AIRFLOW_FERNET_KEY)                                            # Fernet: base64 url-safe của 32 byte
        value="$(python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')" ;;
      LANGFUSE_PUBLIC_KEY)     value="pk-lf-$(rand_hex)" ;;          # định dạng key project Langfuse
      LANGFUSE_SECRET_KEY)     value="sk-lf-$(rand_hex)" ;;
      LANGFUSE_ENCRYPTION_KEY) value="$(rand_hex)$(rand_hex)" ;;     # Langfuse đòi đúng 64 ký tự hex (256 bit)
      *) value="$(rand_hex)" ;;
    esac
  fi
  sed -i "/^${key}=/d" "$ENV_FILE"
  printf '%s=%s\n' "$key" "$value" >> "$ENV_FILE"
  added=$((added+1))
done < .env.example
echo "init-env: $ENV_FILE thêm $added biến (biến đã có giữ nguyên)"

if [ ! -f "$LLM_FILE" ]; then
  cp .llm.env.example "$LLM_FILE"
  chmod 600 "$LLM_FILE"
  echo "init-env: đã tạo $LLM_FILE từ mẫu -> HÃY ĐIỀN LLM_MODEL và LLM_API_KEY rồi chạy lại" >&2
  exit 2
fi
chmod 600 "$LLM_FILE"
for k in LLM_MODEL LLM_API_KEY; do
  grep -qE "^${k}=.+" "$LLM_FILE" || { echo "init-env: $LLM_FILE thiếu $k" >&2; exit 2; }
done
echo "init-env: $LLM_FILE OK"
