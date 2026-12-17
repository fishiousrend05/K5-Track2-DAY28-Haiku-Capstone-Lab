#!/usr/bin/env bash
# Chờ mọi service của project healthy (thay cho `docker compose up --wait`, vốn hỏng với service chạy một lần).
# Service chạy lâu dài: BẮT BUỘC có healthcheck và phải "healthy".
# Container đang chạy mà không có healthcheck = service chạy một lần chưa xong -> chờ tới khi "exited" mã 0.
# Dùng: wait-healthy.sh [timeout_giây]
set -euo pipefail
TIMEOUT="${1:-600}"
COMPOSE="${COMPOSE:-docker compose}"
start=$(date +%s)

while :; do
  pending=()
  failed=()
  while IFS='|' read -r svc state health code; do
    [ -z "$svc" ] && continue
    case "$state" in
      exited)
        [ "$code" = "0" ] || failed+=("$svc(exit=$code)") ;;
      running)
        if [ -z "$health" ]; then pending+=("$svc(chạy một lần)")
        elif [ "$health" != "healthy" ]; then pending+=("$svc($health)"); fi ;;
      *)
        pending+=("$svc($state)") ;;
    esac
  done < <($COMPOSE ps -a --format '{{.Service}}|{{.State}}|{{.Health}}|{{.ExitCode}}')

  if [ ${#failed[@]} -gt 0 ]; then
    echo "wait-healthy: lỗi: ${failed[*]}" >&2
    exit 1
  fi
  if [ ${#pending[@]} -eq 0 ]; then
    echo "wait-healthy: tất cả sẵn sàng sau $(( $(date +%s) - start ))s"
    exit 0
  fi
  if [ $(( $(date +%s) - start )) -ge "$TIMEOUT" ]; then
    echo "wait-healthy: hết ${TIMEOUT}s, còn chờ: ${pending[*]}" >&2
    exit 1
  fi
  printf 'wait-healthy: chờ %s\n' "${pending[*]}"
  sleep 5
done
