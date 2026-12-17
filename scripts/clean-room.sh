#!/usr/bin/env bash
# Tổng duyệt "máy trống" như giảng viên chấm (CP7, rubric A + D):
#   1. make clean ở repo này (XÓA mọi volume của project vin-day28) + xóa image app tự build
#   2. git clone nhánh đã push từ GitHub vào thư mục mới trong WSL (không dùng /mnt/c)
#   3. chỉ chép .llm.env (key LLM, giảng viên tự tạo); .env do make up tự sinh, models/ tự tải
#   4. make up (đo thời gian) -> make up lần 2 (idempotent) -> make test RUNS=3 -> make verify CHAOS=0
#   5. ghi evidence/cp7-clean-room.txt ở repo này, chép bản make test của clone về evidence/acceptance/
#   6. make clean ở clone (repo này cần make up lại sau đó)
# Giới hạn (ghi trong báo cáo): image bên thứ ba đã kéo và cache build của Docker vẫn còn.
#   BRANCH=cp7-handover CLONE_DIR=~/day28-clean scripts/clean-room.sh
set -uo pipefail
SRC=$(cd "$(dirname "$0")/.." && pwd)
BRANCH=${BRANCH:-$(git -C "$SRC" branch --show-current)}
DEST=${CLONE_DIR:-$HOME/day28-clean}
URL=$(git -C "$SRC" remote get-url origin)
OUT="$SRC/evidence/cp7-clean-room.txt"
export COMPOSE_PROFILES=core,data,agents,obs
LOG=$(mktemp)
rec() { echo "$*" | tee -a "$LOG"; }
ts() { date -Iseconds; }
fail=0

[ -f "$SRC/.llm.env" ] || { echo "thiếu $SRC/.llm.env"; exit 1; }
git -C "$SRC" fetch -q origin "$BRANCH" || { echo "nhánh $BRANCH chưa có trên origin: push trước"; exit 1; }
LOCAL=$(git -C "$SRC" rev-parse HEAD); REMOTE=$(git -C "$SRC" rev-parse "origin/$BRANCH")
[ "$LOCAL" = "$REMOTE" ] || echo "CẢNH BÁO: HEAD ($LOCAL) khác origin/$BRANCH ($REMOTE): clone sẽ lấy bản trên GitHub"

rec "# CP7 tổng duyệt máy trống — $(ts)"
rec "nguồn: ${URL%%://*}://…/$(basename "${URL%.git}") nhánh $BRANCH commit ${REMOTE:0:7}"
rec "máy: $(uname -sr) · $(nproc) CPU · RAM Docker $(docker info --format '{{.MemTotal}}' | awk '{printf "%.1f GiB", $1/1073741824}') · Docker $(docker version --format '{{.Server.Version}}')"

rec ""; rec "== 1. Dọn sạch ($(ts))"
make -C "$SRC" --no-print-directory clean >/dev/null 2>&1
docker image rm -f vin-day28/app:dev >/dev/null 2>&1
left=$(docker volume ls -q --filter label=com.docker.compose.project=vin-day28 | wc -l)
rec "  volume còn lại của vin-day28: $left · image vin-day28/app:dev: $(docker image inspect vin-day28/app:dev >/dev/null 2>&1 && echo còn || echo đã xóa)"
[ "$left" -eq 0 ] || fail=1

rec ""; rec "== 2. Clone mới ($(ts))"
rm -rf "$DEST"
git clone -q --branch "$BRANCH" "$URL" "$DEST" || { rec "  clone thất bại"; exit 1; }
cp "$SRC/.llm.env" "$DEST/.llm.env"; chmod 600 "$DEST/.llm.env"
cd "$DEST"
rec "  $DEST: commit $(git rev-parse --short HEAD) · .env: $([ -f .env ] && echo có || echo không) · models/: $([ -d models ] && echo có || echo không) · chỉ chép .llm.env"

rec ""; rec "== 3. make up từ máy trống ($(ts))"
t=$(date +%s)
if make up > "$DEST/make-up.log" 2>&1; then rec "  make up: OK sau $(( $(date +%s) - t ))s"
else rec "  make up: LỖI sau $(( $(date +%s) - t ))s"; tail -30 "$DEST/make-up.log" | sed 's/^/    /' | tee -a "$LOG"; fail=1; fi
up=$(docker compose ps --format '{{.Health}}' | grep -c healthy); total=$(docker compose ps -q | wc -l)
rec "  container: $total chạy, $up healthy"
rec "  .env tự sinh: $([ -f .env ] && echo có || echo không) · mô hình: $(ls models 2>/dev/null | tr '\n' ' ')"
docker compose ps --format '{{.Service}} {{.State}} {{.Health}}' | sort | sed 's/^/    /' | tee -a "$LOG" >/dev/null

rec ""; rec "== 4. make up lần 2 (không hỏng gì) ($(ts))"
t=$(date +%s)
if make up > "$DEST/make-up-2.log" 2>&1; then rec "  make up lần 2: OK sau $(( $(date +%s) - t ))s, $(docker compose ps --format '{{.Health}}' | grep -c healthy) healthy"
else rec "  make up lần 2: LỖI"; fail=1; fi

rec ""; rec "== 5. make test RUNS=3 ($(ts))"
sleep 60
if make test RUNS=3 > "$DEST/make-test.log" 2>&1; then rec "  make test RUNS=3: ĐẠT"; else rec "  make test RUNS=3: KHÔNG ĐẠT"; fail=1; fi
grep -E "^# make test|^--- lần|=> |Langfuse|log agent|TỔNG|kết thúc" "$DEST/make-test.log" | sed 's/^/  /' | tee -a "$LOG" >/dev/null
mkdir -p "$SRC/evidence/acceptance"; cp "$DEST"/evidence/acceptance/*.txt "$SRC/evidence/acceptance/" 2>/dev/null

rec ""; rec "== 6. make verify CHAOS=0 ($(ts))"
sleep 60
make -k verify CHAOS=0 > "$DEST/make-verify.log" 2>&1 || fail=1      # -k: một chặng lỗi vẫn chạy các chặng sau
grep -E "verify —|^== kết quả|\[FAIL\]" "$DEST/make-verify.log" | sed 's/^/  /' | tee -a "$LOG" >/dev/null

rec ""; rec "== 7. RAM ($(ts))"
docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' $(docker compose ps -q) | sed 's/^vin-day28-//' | sort > "$DEST/stats.txt"
sed 's/^/    /' "$DEST/stats.txt" | tee -a "$LOG" >/dev/null
rec "  tổng: $(python3 -c "
import re,sys
u={'KiB':1/1024,'MiB':1,'GiB':1024,'B':1/1048576}
t=0
for l in open('$DEST/stats.txt'):
    m=re.search(r'([\d.]+)(GiB|MiB|KiB|B) /',l)
    t+=float(m.group(1))*u[m.group(2)] if m else 0
print(round(t),'MiB')")"

rec ""; rec "== 8. Bí mật trong log của clone ($(ts))"
scripts/secret-scan.sh 2>&1 | grep -E "log [0-9]+ container|SẠCH|VẤN ĐỀ" | sed 's/^/  /' | tee -a "$LOG" >/dev/null

rec ""; rec "== kết luận: $([ "$fail" -eq 0 ] && echo ĐẠT || echo 'CÓ LỖI') ($(ts))"
make clean >/dev/null 2>&1
rec "(đã make clean ở clone; chạy 'make up' ở $SRC để dựng lại)"
cp "$LOG" "$OUT"
exit "$fail"
