#!/usr/bin/env bash
# CP2 · Dữ liệu và CDC: tự kiểm theo guides/PHASES.md, ghi bằng chứng vào evidence/cp2-cdc.txt.
# Không in mật khẩu. Thoát mã khác 0 nếu có kiểm tra rớt.
# Lưu ý: bước "sự kiện sống" SỬA thật credit_vnd của một khách (±1 triệu, vẫn trong trần) để sinh sự kiện CDC.
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

OUT=evidence/cp2-cdc.txt
COMPOSE="${COMPOSE:-docker compose}"
CONNECT=http://127.0.0.1:28115
SEED="${SEED:-42}"
mkdir -p evidence
exec > >(tee "$OUT") 2>&1

pass=0; fail=0
ok()   { echo "  [PASS] $*"; pass=$((pass+1)); }
bad()  { echo "  [FAIL] $*"; fail=$((fail+1)); }
sec()  { echo; echo "== $*"; }
psqlc() { $COMPOSE exec -T postgres psql -U postgres -d capstone -Atc "$1"; }
kx()   { local tool=$1; shift; $COMPOSE exec -T -e KAFKA_HEAP_OPTS=-Xmx128m kafka "/opt/kafka/bin/$tool" --bootstrap-server localhost:9092 "$@"; }
endoff() { kx kafka-get-offsets.sh --topic "$1" --time -1 2>/dev/null | awk -F: '{s+=$3} END{print s+0}'; }

echo "CP2 data+CDC verify — $(date -Iseconds) | SEED=$SEED"
sec "containers"
$COMPOSE ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Health}}' | grep -E 'SERVICE|seed|kafka|connect|register-cdc|postgres'

# ------------------------------------------------------------------ datagen
sec "bộ sinh dữ liệu xác định"
if scripts/datagen-check.sh "$SEED"; then ok "cùng seed -> cùng checksum (2 container riêng); seed khác -> checksum khác"
else bad "datagen không xác định"; fi

# ------------------------------------------------------------------ postgres
sec "dữ liệu nguồn trong Postgres"
read -r na no nr <<<"$(psqlc "select (select count(*) from crm.accounts), (select count(*) from erp.orders), (select count(*) from erp.credit_requests)" | tr '|' ' ')"
[ "$na" -ge 200 ] && [ "$no" -ge 2000 ] && [ "$nr" -ge 300 ] && ok "số dòng: accounts=$na orders=$no credit_requests=$nr" \
  || bad "số dòng thiếu: accounts=$na orders=$no credit_requests=$nr"
nreg=$(psqlc "select count(distinct region) from crm.accounts")
[ "$nreg" -eq 8 ] && ok "8 vùng: $(psqlc "select string_agg(region||'='||n, ', ' order by region) from (select region, count(*) n from crm.accounts group by 1) t")" || bad "số vùng = $nreg"
over=$(psqlc "select count(*) from crm.accounts where credit_vnd > case segment when 'sme' then 400000000 when 'mid' then 2000000000 else 10000000000 end")
[ "$over" -eq 0 ] && ok "0 khách vượt trần phân khúc" || bad "$over khách vượt trần"
nm=$(psqlc "select (select count(*) from crm.accounts where credit_vnd % 1000000 <> 0) + (select count(*) from erp.orders where amount_vnd % 1000000 <> 0) + (select count(*) from erp.credit_requests where requested_vnd % 1000000 <> 0)")
[ "$nm" -eq 0 ] && ok "mọi số tiền là bội của 1.000.000 VND" || bad "$nm số tiền không phải bội 1 triệu"
echo "  phân khúc: $(psqlc "select string_agg(segment||'='||n, ', ' order by segment) from (select segment, count(*) n from crm.accounts group by 1) t")"
echo "  trạng thái đơn: $(psqlc "select string_agg(status||'='||n, ', ' order by status) from (select status, count(*) n from erp.orders group by 1) t")"
echo "  ví dụ: $(psqlc "select id||' | '||display_name||' | '||region||' | '||segment||' | '||credit_vnd from crm.accounts order by id limit 1")"

# ------------------------------------------------------------------ connector
sec "Debezium connector"
st=$(curl -s "$CONNECT/connectors/day28-cdc/status")
cs=$(printf '%s' "$st" | python3 -c "import sys,json; d=json.load(sys.stdin); print(d['connector']['state'], *[t['state'] for t in d['tasks']])" 2>/dev/null)
[ "$cs" = "RUNNING RUNNING" ] && ok "connector day28-cdc: connector=RUNNING task=RUNNING" || bad "trạng thái connector: '$cs'"
pw=$(curl -s "$CONNECT/connectors/day28-cdc/config" | python3 -c "import sys,json; print(json.load(sys.stdin).get('database.password'))" 2>/dev/null)
[ "$pw" = '${env:CDC_PASSWORD}' ] && ok "REST /config không lộ mật khẩu (thấy \${env:CDC_PASSWORD})" || bad "database.password trong /config không phải tham chiếu env"
slot=$(psqlc "select slot_name||' active='||active from pg_replication_slots where slot_name='day28_slot'")
[ -n "$slot" ] && ok "replication slot: $slot" || bad "không có slot day28_slot"
leak=0; $COMPOSE logs --no-color connect register-cdc 2>/dev/null | grep -qF "$CDC_PASSWORD" && leak=1
[ $leak = 0 ] && ok "log connect/register-cdc không chứa mật khẩu cdc" || bad "mật khẩu cdc xuất hiện trong log!"

# ------------------------------------------------------------------ topics + snapshot
sec "topic và snapshot"
topics=$(kx kafka-topics.sh --list 2>/dev/null | grep '^vin\.' | sort | tr '\n' ' ')
echo "  topics: $topics"
for t in vin.crm.accounts vin.erp.credit_requests vin.erp.orders; do
  case " $topics " in *" $t "*) ok "có topic $t";; *) bad "thiếu topic $t";; esac
done
for pair in "vin.crm.accounts:crm.accounts" "vin.erp.orders:erp.orders" "vin.erp.credit_requests:erp.credit_requests"; do
  t=${pair%%:*}; tbl=${pair#*:}
  end=$(endoff "$t"); rows=$(psqlc "select count(*) from $tbl")
  parts=$(kx kafka-topics.sh --describe --topic "$t" 2>/dev/null | grep -o 'PartitionCount: *[0-9]*' | grep -o '[0-9]*$')
  nr=$(kx kafka-console-consumer.sh --topic "$t" --from-beginning --max-messages "$end" --timeout-ms 20000 2>/dev/null \
       | python3 -c "import sys,json
n=0
for line in sys.stdin:
    line=line.strip()
    if line and line!='null' and json.loads(line).get('op')=='r': n+=1
print(n)")
  [ "$nr" = "$rows" ] && ok "$t: snapshot op=r $nr = $rows dòng $tbl (end offset $end, partitions=$parts)" \
    || bad "$t: snapshot op=r $nr != $rows dòng $tbl (end offset $end)"
done
sec "message mẫu (offset 0 của vin.crm.accounts, dạng Bronze sẽ đọc)"
kx kafka-console-consumer.sh --topic vin.crm.accounts --partition 0 --offset 0 --max-messages 1 --timeout-ms 15000 \
   --property print.key=true --property key.separator=' | ' 2>/dev/null | cut -c1-900 | sed 's/^/  /'

# ------------------------------------------------------------------ live change
sec "sự kiện sống: sửa credit_vnd -> thấy trong topic"
IFS='|' read -r aid credit seg <<<"$(psqlc "select id, credit_vnd, segment from crm.accounts where status='active' order by id limit 1")"
case "$seg" in sme) cap=400000000;; mid) cap=2000000000;; *) cap=10000000000;; esac
new=$((credit + 1000000)); [ "$new" -gt "$cap" ] && new=$((credit - 1000000))
start=$(endoff vin.crm.accounts)
t0=$(date +%s%3N)
psqlc "update crm.accounts set credit_vnd = $new where id = '$aid'" >/dev/null
msg=$(kx kafka-console-consumer.sh --topic vin.crm.accounts --partition 0 --offset "$start" --max-messages 1 --timeout-ms 30000 2>/dev/null)
t1=$(date +%s%3N)
res=$(printf '%s' "$msg" | python3 -c "import sys,json
d=json.loads(sys.stdin.read())
a=d.get('after') or {}
print(d.get('op'), a.get('id'), a.get('credit_vnd'), (d.get('before') or {}).get('credit_vnd'), d['ts_ms']-d['source']['ts_ms'])" 2>/dev/null)
read -r op mid mcredit mbefore dly <<<"$res"
echo "  UPDATE crm.accounts SET credit_vnd: $aid $credit -> $new (offset $start)"
[ "$op" = u ] && [ "$mid" = "$aid" ] && [ "$mcredit" = "$new" ] \
  && ok "nhận sự kiện op=u id=$mid credit_vnd=$mcredit (before=$mbefore); Debezium trễ ${dly} ms, từ UPDATE tới đọc được $((t1 - t0)) ms" \
  || bad "không thấy sự kiện đúng: '$res'"

sec "kết quả: $pass PASS, $fail FAIL"
[ $fail -eq 0 ]
