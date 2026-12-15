#!/usr/bin/env bash
# Đăng ký (hoặc cập nhật) connector Debezium bằng PUT: idempotent. Chạy trong container register-cdc.
# Mật khẩu không nằm trong cấu hình: connector đọc ${env:CDC_PASSWORD} qua EnvVarConfigProvider của worker.
set -euo pipefail
CONNECT="${CONNECT_URL:-http://connect:8083}"
NAME=day28-cdc

code=$(curl -s -o /tmp/put.json -w '%{http_code}' -X PUT -H 'Content-Type: application/json' \
       --data @/cdc/connector.json "$CONNECT/connectors/$NAME/config")
case "$code" in
  200) echo "register-cdc: cập nhật $NAME (cấu hình đã có)";;
  201) echo "register-cdc: tạo mới $NAME";;
  *)   echo "register-cdc: PUT lỗi HTTP $code: $(head -c 500 /tmp/put.json)" >&2; exit 1;;
esac

for i in $(seq 1 60); do
  s=$(curl -s "$CONNECT/connectors/$NAME/status" || true)
  c=$(printf '%s' "$s" | grep -o '"connector":{"state":"[A-Z]*"' | grep -o '[A-Z]*"$' | tr -d '"' || true)
  t=$(printf '%s' "$s" | grep -o '"tasks":\[{"id":0,"state":"[A-Z]*"' | grep -o '[A-Z]*"$' | tr -d '"' || true)
  if [ "$c" = RUNNING ] && [ "$t" = RUNNING ]; then
    echo "register-cdc: connector=$c task=$t"
    exit 0
  fi
  if [ "$c" = FAILED ] || [ "$t" = FAILED ]; then
    echo "register-cdc: FAILED: $(printf '%s' "$s" | head -c 800)" >&2
    exit 1
  fi
  sleep 2
done
echo "register-cdc: hết thời gian chờ RUNNING: $s" >&2
exit 1
