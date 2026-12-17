#!/usr/bin/env bash
# Kiểm bind mount từ repo trong các container đang chạy; mount RỖNG thì tạo lại container đó.
# Lý do (lỗi thật CP6): Docker Desktop khởi động lại các container `restart: unless-stopped` TRƯỚC khi WSL mount /mnt/c,
# nên bind mount từ repo thành thư mục rỗng (Airflow mất DAG -> pipeline đứng; config LiteLLM/Prometheus rỗng).
# `docker compose up -d` không tạo lại container "không đổi cấu hình", nên phải tự kiểm. Idempotent; `make up` gọi.
set -uo pipefail
cd "$(dirname "$0")/.."
REPO="$(pwd -P)"
COMPOSE="${COMPOSE:-docker compose}"
bad=()
for c in $($COMPOSE ps -q 2>/dev/null); do
  svc=$(docker inspect -f '{{index .Config.Labels "com.docker.compose.service"}}' "$c")
  while IFS='|' read -r src dst; do
    [ -z "$src" ] && continue
    case "$src" in "$REPO"/*) ;; *) continue ;; esac
    # nguồn trên host có nội dung mà đích trong container rỗng -> mount hỏng
    [ -e "$src" ] || continue
    if [ -d "$src" ]; then [ -n "$(ls -A "$src" 2>/dev/null)" ] || continue; fi
    if docker exec "$c" sh -c "[ -f \"$dst\" ] && [ -s \"$dst\" ] || [ -d \"$dst\" ] && [ -n \"\$(ls -A \"$dst\" 2>/dev/null)\" ]" 2>/dev/null; then
      continue
    elif ! docker exec "$c" true 2>/dev/null; then
      continue                                                  # container không chạy hoặc image không có sh: bỏ qua
    fi
    echo "check-mounts: $svc: $dst rỗng (nguồn ${src#"$REPO"/})"
    bad+=("$svc")
  done < <(docker inspect -f '{{range .Mounts}}{{if eq .Type "bind"}}{{.Source}}|{{.Destination}}{{"\n"}}{{end}}{{end}}' "$c")
done
if [ ${#bad[@]} -eq 0 ]; then echo "check-mounts: mọi bind mount từ repo đều có nội dung"; exit 0; fi
mapfile -t uniq < <(printf '%s\n' "${bad[@]}" | sort -u)
echo "check-mounts: tạo lại ${uniq[*]}"
$COMPOSE up -d --force-recreate --no-deps "${uniq[@]}"
