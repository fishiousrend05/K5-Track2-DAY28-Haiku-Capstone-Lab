#!/usr/bin/env bash
# Tính xác định của bộ sinh dữ liệu: 2 lần chạy cùng seed (2 container riêng) -> cùng checksum; seed khác -> khác.
set -euo pipefail
SEED="${1:-42}"
IMG="${APP_IMAGE:-vin-day28/app:dev}"
OTHER=$((SEED + 1))

run() { docker run --rm "$IMG" python -m day28.datagen --seed "$1" --out /tmp/gen -q; }
a=$(run "$SEED"); b=$(run "$SEED"); c=$(run "$OTHER")
echo "  seed=$SEED lần 1: $a"
echo "  seed=$SEED lần 2: $b"
echo "  seed=$OTHER      : $c"
docker run --rm "$IMG" sh -c "python -m day28.datagen --seed $SEED --out /tmp/gen >/dev/null && cat /tmp/gen/SHA256SUMS" | sed 's/^/    /'
[ "$a" = "$b" ] && [ "$a" != "$c" ]
