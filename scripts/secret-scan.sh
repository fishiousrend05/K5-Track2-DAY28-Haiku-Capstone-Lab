#!/usr/bin/env bash
# Quét bí mật trước khi nộp (rubric: lộ khóa -15). CHỈ in số đếm và tên nơi trùng, không bao giờ in giá trị.
#   1. toàn bộ lịch sử git (mọi nhánh, mọi commit): repo công khai nên lịch sử cũng là "repo"
#   2. cây làm việc + evidence/ + submission/
#   3. log của mọi container trong project
#   4. câu grep tự kiểm của SUBMISSION.md
# Hai loại so khớp: mẫu khóa phổ biến, và GIÁ TRỊ THẬT trong .env/.llm.env (bí mật nào lọt ra ngoài đều bắt được).
set -uo pipefail
cd "$(dirname "$0")/.."
export COMPOSE_PROFILES="${COMPOSE_PROFILES:-core,data,agents,obs}"
fail=0
pass() { echo "  [PASS] $*"; }
bad()  { echo "  [FAIL] $*"; fail=1; }

PATTERNS='sk-[A-Za-z0-9]{20,}|sk-lf-[a-f0-9]{8,}|AIza[0-9A-Za-z_-]{30,}|AQ\.[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}|BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY|ghp_[A-Za-z0-9]{30,}|xox[bp]-[A-Za-z0-9-]{10,}'
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT

# giá trị thật (>= 12 ký tự) từ .env và .llm.env; bỏ các khóa không bí mật (tên model, user, URL, public key Langfuse)
python3 - > "$TMP/values" <<'PY'
import pathlib, re
skip = re.compile(r"^(LLM_MODEL|.*_USER|.*_URL|.*_HOST|.*_DIR|.*_REPO|SEED|LANGFUSE_PUBLIC_KEY|COMPOSE_.*)$")
for f in (".env", ".llm.env"):
    p = pathlib.Path(f)
    if not p.is_file():
        continue
    for line in p.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            v = v.strip().strip("'\"")
            if len(v) >= 12 and not skip.match(k.strip()):
                print(v)
PY
NV=$(wc -l < "$TMP/values")
echo "secret-scan — $(date -Iseconds) · so khớp ${NV} giá trị thật từ .env/.llm.env + mẫu khóa"

# đếm số dòng của luồng vào ($1 = nhãn) trùng mẫu hoặc trùng giá trị thật
scan() {
  local label=$1 f="$TMP/in"
  cat > "$f"
  local p v
  p=$(grep -aEc "$PATTERNS" "$f" || true)
  v=0
  [ "$NV" -gt 0 ] && v=$(grep -aFc -f "$TMP/values" "$f" || true)
  if [ "${p:-0}" -eq 0 ] && [ "${v:-0}" -eq 0 ]; then pass "$label: 0 mẫu khóa, 0 giá trị thật ($(wc -l < "$f") dòng)"
  else bad "$label: ${p} dòng trùng mẫu khóa, ${v} dòng trùng giá trị thật"; fi
}

# 1. lịch sử git: mọi commit của mọi nhánh (cả local và remote đã fetch)
git log -p --all --no-color --no-ext-diff 2>/dev/null | scan "lịch sử git ($(git rev-list --all | wc -l) commit)"
# tệp cấm từng được commit?
banned=$(git log --all --name-only --format= | grep -E '(^|/)(\.env|\.llm\.env)$|^models/' | sort -u)
[ -z "$banned" ] && pass "chưa từng commit .env/.llm.env/models/" || bad "đã từng commit: $banned"

# 2. cây làm việc (tệp git theo dõi + tệp mới chưa bỏ qua)
{ git ls-files; git ls-files --others --exclude-standard; } | sort -u | while read -r f; do [ -f "$f" ] && cat "$f"; done \
  | scan "cây làm việc"
for d in evidence submission; do
  [ -d "$d" ] && find "$d" -type f -exec cat {} + | scan "$d/"
done

# 3. log mọi container của project (kể cả đã dừng)
ids=$(docker compose ps -aq 2>/dev/null)
if [ -n "$ids" ]; then
  n=$(echo "$ids" | wc -l)
  for id in $ids; do docker logs "$id" 2>&1; done | scan "log ${n} container"
else
  echo "  [SKIP] không có container nào đang có (stack chưa chạy)"
fi

# 4. câu tự kiểm trong SUBMISSION.md (loại SUBMISSION.md và tệp này: cả hai chứa chính câu lệnh)
hits=$(grep -rIEl "sk-or-|BEGIN (RSA|PRIVATE)|password\s*=\s*['\"][^\$]" . --exclude-dir=.git --exclude-dir=models \
        --exclude=SUBMISSION.md --exclude=secret-scan.sh 2>/dev/null)
[ -z "$hits" ] && pass "grep tự kiểm của SUBMISSION.md: không có gì" || bad "grep tự kiểm trùng: $hits"

[ "$fail" -eq 0 ] && echo "== secret-scan: SẠCH" || echo "== secret-scan: CÓ VẤN ĐỀ (xem dòng FAIL)"
exit "$fail"
