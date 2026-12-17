#!/usr/bin/env bash
# CP3 · Lakehouse + Airflow + tri thức: tự kiểm theo docs/CP3-DESIGN.md mục 9, ghi bằng chứng vào evidence/cp3-lakehouse.txt.
# Không in mật khẩu hay token. Thoát mã khác 0 nếu có kiểm tra rớt. Mất khoảng 6–10 phút.
# Lưu ý: script SỬA dữ liệu nguồn thật để sinh sự kiện CDC:
#   - credit_vnd của một khách ±1 triệu (vẫn trong trần, giữ lại);
#   - một khách sme tạm lên 401 triệu rồi HOÀN TÁC;
#   - chèn rồi xóa một khách thử C-<max+1> (dữ liệu seed giữ nguyên).
set -uo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a

OUT=evidence/cp3-lakehouse.txt
COMPOSE="${COMPOSE:-docker compose}"
PIPE=http://127.0.0.1:28116
AF=http://127.0.0.1:28102/api/v1
CDC_DAG=day28_cdc_pipeline
DOCS_DAG=day28_docs_pipeline
TIMEOUT="${CP3_TIMEOUT:-300}"
mkdir -p evidence
exec > >(tee "$OUT") 2>&1

pass=0; fail=0
ok()   { echo "  [PASS] $*"; pass=$((pass+1)); }
bad()  { echo "  [FAIL] $*"; fail=$((fail+1)); }
sec()  { echo; echo "== $*"; }
psqlc() { $COMPOSE exec -T postgres psql -U postgres -d capstone -Atc "$1"; }
api()  { curl -s --max-time 30 -H "Authorization: Bearer $PIPELINE_TOKEN" "$PIPE$1"; }
code() { curl -s --max-time 30 -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $PIPELINE_TOKEN" "$PIPE$1"; }
af()   { curl -s --max-time 30 -u "admin:$AIRFLOW_ADMIN_PASSWORD" "$AF$1"; }
# py 'biểu thức trên d' : đọc JSON từ stdin, in kết quả biểu thức (lỗi -> rỗng)
py()   { python3 -c "import sys,json
try:
    d=json.load(sys.stdin)
    r=$1
    print('' if r is None else r)
except Exception:
    print('')"; }
now()  { date +%s.%N; }
since() { python3 -c "print(round($(now) - $1, 1))"; }
# chờ tới khi lệnh (chuỗi) thành công; trả 0 nếu kịp
wait_for() { local t=$1; shift; local end=$(( $(date +%s) + t )); while [ "$(date +%s)" -lt "$end" ]; do eval "$*" && return 0; sleep 3; done; return 1; }
pubv() { api /publication | py "d['gold_version']"; }
cap_of() { case "$1" in sme) echo 400000000;; mid) echo 2000000000;; *) echo 10000000000;; esac; }

echo "CP3 lakehouse verify — $(date -Iseconds)"
sec "containers"
$COMPOSE ps -a --format 'table {{.Service}}\t{{.State}}\t{{.Health}}' | grep -E 'SERVICE|pipeline|airflow|minio|qdrant'

# ------------------------------------------------------------------ 0. trạng thái
sec "0. trạng thái ban đầu"
[ "$(curl -s -o /dev/null -w '%{http_code}' $PIPE/publication)" = 401 ] && ok "/publication không token -> 401" || bad "/publication không token không trả 401"
if wait_for "$TIMEOUT" '[ "$(code /publication)" = 200 ]'; then ok "Gold đã công bố: gold_version=$(pubv)"
else bad "Gold chưa được công bố sau ${TIMEOUT}s"; fi
for d in $CDC_DAG $DOCS_DAG; do
  p=$(af "/dags/$d" | py "d['is_paused']")
  [ "$p" = False ] && ok "DAG $d đang bật" || bad "DAG $d: is_paused='$p'"
  last=$(af "/dags/$d/dagRuns?order_by=-execution_date&limit=10" | py "next((r['dag_run_id']+' '+r['state'] for r in d['dag_runs'] if r['state'] in ('success','failed')), None)")
  case "$last" in *success) ok "DAG $d: lần chạy xong gần nhất $last";; *) bad "DAG $d: lần chạy xong gần nhất '$last'";; esac
done
api /tables | python3 -c "import sys,json
d=json.load(sys.stdin)
for k,v in d['tables'].items(): print(f'  {k:24} ' + ('CHƯA CÓ' if v is None else f'v{v[\"version\"]:<4} {v[\"rows\"]} dòng'))"
nt=$(api /tables | py "sum(v is not None for v in d['tables'].values())")
[ "$nt" = 8 ] && ok "đủ 8 bảng Delta (bronze/silver/gold + documents)" || bad "chỉ có $nt/8 bảng Delta"

# ------------------------------------------------------------------ 1. độ tươi
sec "1. độ tươi: sửa nguồn -> Gold -> serving"
IFS='|' read -r aid credit seg <<<"$(psqlc "select id, credit_vnd, segment from crm.accounts where status='active' and segment='mid' order by id limit 1")"
cap=$(cap_of "$seg"); new=$((credit + 1000000)); [ "$new" -gt "$cap" ] && new=$((credit - 1000000))
gv0=$(pubv); t0=$(now)
psqlc "update crm.accounts set credit_vnd = $new where id = '$aid'" >/dev/null
echo "  UPDATE $aid credit_vnd $credit -> $new (gold_version trước: $gv0)"
if wait_for "$TIMEOUT" '[ "$(api /facts/$aid | py "d[\"credit_vnd\"] == $new and d[\"gold_version\"] > $gv0")" = True ]'; then
  el=$(since "$t0"); gv1=$(pubv)
  ok "/facts/$aid có credit_vnd=$new ở gold_version=$gv1 sau ${el}s (từ UPDATE tới đọc được qua API)"
  srv=$(psqlc "select credit_vnd||' v'||gold_version from serving.account_features where account_id='$aid'")
  [ "$srv" = "$new v$gv1" ] && ok "serving.account_features khớp: $srv" || bad "serving.account_features = '$srv', mong '$new v$gv1'"
  dly=$(api /publication | py "d['cdc_delay_seconds']")
  python3 -c "import sys; v=float('$dly' or 'nan'); sys.exit(0 if 0 <= v < 600 else 1)" 2>/dev/null \
    && ok "manifest ghi cdc_delay_seconds=$dly (sự kiện cũ nhất chưa công bố -> công bố)" || bad "cdc_delay_seconds bất thường: '$dly'"
else bad "sau ${TIMEOUT}s /facts/$aid vẫn chưa thấy $new: $(api /facts/$aid | cut -c1-200)"; fi

# ------------------------------------------------------------------ 2. contract
sec "2. contract chặn dữ liệu vượt trần"
IFS='|' read -r sid scredit <<<"$(psqlc "select id, credit_vnd from crm.accounts where status='active' and segment='sme' order by id limit 1")"
pub0=$(api /publication | py "f\"{d['gold_version']}|{d['published_at']}\"")
t0=$(now); t0s=$(date -u +%Y-%m-%dT%H:%M:%S)
psqlc "update crm.accounts set credit_vnd = 401000000 where id = '$sid'" >/dev/null
echo "  UPDATE $sid (sme, trần 400 triệu) credit_vnd $scredit -> 401000000; bản công bố trước: $pub0"
findfail() { af "/dags/$CDC_DAG/dagRuns?order_by=-execution_date&limit=8" | py "next((r['dag_run_id'] for r in d['dag_runs'] if r['state']=='failed' and (r.get('end_date') or '') >= '$t0s'), None)"; }
if wait_for "$TIMEOUT" '[ -n "$(findfail)" ]'; then
  run=$(findfail); enc=$(python3 -c "import urllib.parse,sys; print(urllib.parse.quote(sys.argv[1], safe=''))" "$run")
  ti=$(af "/dags/$CDC_DAG/dagRuns/$enc/taskInstances" | py "' '.join(f\"{t['task_id']}={t['state']}\" for t in sorted(d['task_instances'], key=lambda t: t['task_id']))")
  echo "  DAG run $run (sau ${t0:+$(since "$t0")}s): $ti"
  case " $ti " in *" contract_check=failed "*) ok "contract_check=failed";; *) bad "contract_check không failed";; esac
  case " $ti " in *" silver_to_gold=upstream_failed "*) ok "silver_to_gold=upstream_failed (Gold không chạy)";; *) bad "silver_to_gold không upstream_failed";; esac
  case " $ti " in *" publish=upstream_failed "*) ok "publish=upstream_failed (không công bố)";; *) bad "publish không upstream_failed";; esac
  tries=$(af "/dags/$CDC_DAG/dagRuns/$enc/taskInstances/contract_check" | py "d['try_number']")
  [ "$tries" = 1 ] && ok "contract_check chỉ chạy 1 lần (422 -> AirflowFailException, không retry)" || bad "contract_check try_number=$tries"
else bad "không thấy DAG run failed sau ${TIMEOUT}s"; fi
pub1=$(api /publication | py "f\"{d['gold_version']}|{d['published_at']}\"")
[ "$pub1" = "$pub0" ] && ok "/publication không đổi: $pub1" || bad "/publication đã đổi: $pub0 -> $pub1"
fc=$(api /facts/$sid | py "d['credit_vnd']")
[ "$fc" = "$scredit" ] && ok "/facts/$sid vẫn giá trị đã công bố $fc" || bad "/facts/$sid = '$fc'"
sc=$(psqlc "select credit_vnd from serving.account_features where account_id='$sid'")
[ "$sc" = "$scredit" ] && ok "serving.account_features vẫn $sc" || bad "serving.account_features = '$sc'"
rep=$(api /contracts/latest | py "next((f\"{f['check']} violations={f['violations']} sample={json.dumps(f.get('sample'))[:160]}\" for f in d['contract']['failed'] if f['check']=='accounts_credit_within_segment_cap'), None)")
case "$rep" in *"$sid"*) ok "/contracts/latest: $rep";; *) bad "/contracts/latest không có vi phạm của $sid: '$rep'";; esac
qk=$($COMPOSE exec -T pipeline python -c "
from day28.pipeline import lake
ks = sorted(lake.list_keys('quarantine/silver/'))
q = lake.get_json(ks[-1]) if ks else {}
print(ks[-1] if ks else '', '$sid' in str(q))" 2>/dev/null)
case "$qk" in *True) ok "quarantine: s3://lake/${qk% *} chứa $sid";; *) bad "không thấy quarantine chứa $sid: '$qk'";; esac
psqlc "update crm.accounts set credit_vnd = $scredit where id = '$sid'" >/dev/null
gvp=${pub0%%|*}; t1=$(now)
echo "  HOÀN TÁC $sid -> $scredit"
if wait_for "$TIMEOUT" '[ "$(api /publication | py "d[\"gold_version\"] > $gvp")" = True ]'; then
  ok "sau hoàn tác: công bố gold_version=$(pubv) sau $(since "$t1")s, /facts/$sid=$(api /facts/$sid | py "d['credit_vnd']")"
else bad "sau hoàn tác ${TIMEOUT}s vẫn chưa có bản công bố mới"; fi
ov=$(psqlc "select count(*) from serving.account_features where credit_vnd > case segment when 'sme' then 400000000 when 'mid' then 2000000000 else 10000000000 end")
[ "$ov" = 0 ] && ok "serving không có khách vượt trần (0 dòng)" || bad "serving có $ov khách vượt trần"

# ------------------------------------------------------------------ 3. xóa
sec "3. xóa ở nguồn -> biến mất khỏi Gold và serving"
nid="C-$(psqlc "select max(substr(id,3)::int)+1 from crm.accounts")"
reg=$(psqlc "select region from crm.accounts order by id limit 1")
psqlc "insert into crm.accounts(id, display_name, region, segment, status, credit_vnd) values ('$nid', 'Khách thử CP3', '$reg', 'sme', 'active', 100000000)" >/dev/null
echo "  INSERT khách thử $nid ($reg, sme, 100 triệu)"
if wait_for "$TIMEOUT" '[ "$(code /facts/$nid)" = 200 ]'; then
  ok "$nid có trong Gold v$(pubv); serving: $(psqlc "select count(*) from serving.account_features where account_id='$nid'") dòng"
else bad "$nid không vào Gold sau ${TIMEOUT}s"; fi
gvd=$(pubv); t0=$(now)
psqlc "delete from crm.accounts where id = '$nid'" >/dev/null
echo "  DELETE $nid"
if wait_for "$TIMEOUT" '[ "$(code /facts/$nid)" = 404 ]'; then
  sv=$(psqlc "select count(*) from serving.account_features where account_id='$nid'")
  [ "$sv" = 0 ] && ok "$nid biến mất khỏi Gold v$(pubv) và serving sau $(since "$t0")s (deleted_from_serving=$(api /publication | py "d['deleted_from_serving']"))" \
    || bad "$nid còn $sv dòng trong serving"
else bad "$nid vẫn còn trong Gold sau ${TIMEOUT}s"; fi
n1=$(psqlc "select count(*) from crm.accounts"); n2=$(psqlc "select count(*) from serving.account_features")
[ "$n1" = "$n2" ] && ok "số khách nguồn = serving = $n1" || bad "nguồn $n1 != serving $n2"

# ------------------------------------------------------------------ 4. replay
sec "4. replay: chạy lại bước bronze không nhân đôi dữ liệu"
wait_for 120 '[ "$(api /tables | py "d[\"tables\"][\"bronze/cdc\"][\"version\"] == d[\"published\"][\"bronze_version\"]")" = True ]' \
  || echo "  (cảnh báo: Bronze chưa được công bố hết, vẫn kiểm tiếp)"
b0=$(api /tables | py "d['tables']['bronze/cdc']['rows']")
step() { curl -s --max-time 300 -X POST -H "Authorization: Bearer $PIPELINE_TOKEN" -H 'Content-Type: application/json' \
          -d '{"airflow_run_id":"verify-cp3-replay"}' "$PIPE/steps/$1"; }
r1=$(step bronze); r2=$(step bronze)
echo "  lần 1: $(echo "$r1" | cut -c1-200)"
echo "  lần 2: $(echo "$r2" | cut -c1-200)"
b1=$(api /tables | py "d['tables']['bronze/cdc']['rows']")
x1=$(echo "$r1" | py "d['rows']")
[ "$(echo "$r2" | py "d['changed'] is False and d['rows'] == 0")" = True ] && ok "lần 2: changed=false, rows=0 (đọc từ checkpoint, không đọc lại offset cũ)" || bad "lần 2 vẫn ghi: $r2"
[ -n "$b0" ] && [ -n "$x1" ] && [ "$b1" = "$((b0 + x1))" ] && ok "Bronze $b0 -> $b1 dòng (= trước + $x1 dòng mới thật), không trùng offset" || bad "Bronze $b0 -> $b1, lần 1 ghi '$x1'"
dup=$($COMPOSE exec -T pipeline python -c "
from day28.pipeline import lake, cdc
import duckdb
t = lake.read(cdc.BRONZE)
print(duckdb.sql('select count(*) from (select topic, offset_id from t group by 1,2 having count(*) > 1)').fetchone()[0])" 2>/dev/null)
[ "$dup" = 0 ] && ok "Bronze: 0 cặp (topic, offset) trùng" || bad "Bronze có '$dup' cặp (topic, offset) trùng"

# ------------------------------------------------------------------ 5. tìm kiếm
sec "5. tài liệu -> Qdrant: tìm kiếm và lọc theo vai trò"
nf=$(ls data/docs/*.json | wc -l)
qi=$($COMPOSE exec -T pipeline python -c "
from day28 import knowledge as k
q = k._qdrant(); print(k.indexed_docs(q))" 2>/dev/null)
[ "$qi" = "$nf" ] && ok "Qdrant có $qi/$nf tài liệu" || bad "Qdrant có '$qi' tài liệu, thư mục có $nf"
ks() { $COMPOSE exec -T pipeline python -m day28.knowledge "$1" --role "$2" --top-k "${3:-4}" 2>/dev/null; }
Q1="Quy trình đề xuất và phê duyệt nâng hạn mức gồm những bước nào?"
top=$(ks "$Q1" viewer | py "' '.join(f\"{x['doc_id']}({x['score']})\" for x in d)")
echo "  viewer: \"$Q1\" -> $top"
case "$top" in DOC-CREDIT-03*) ok "top-1 là DOC-CREDIT-03";; *) bad "top-1 không phải DOC-CREDIT-03";; esac
Q0="Ai được phê duyệt hạn mức tín dụng?"                # câu đúng như PHASES CP3
p=$(ks "$Q0" viewer 10)
echo "  viewer: \"$Q0\" -> $(echo "$p" | py "' '.join(f\"{x['doc_id']}({x['score']})\" for x in d[:5])")"
c=$(echo "$p" | py "' '.join(x['category'] for x in d[:4])")
[ "$c" = "credit credit credit credit" ] && ok "câu PHASES: top-4 đều là tài liệu tín dụng; DOC-CREDIT-03 (thẩm quyền duyệt) xếp hạng $(echo "$p" | py "next((i+1 for i,x in enumerate(d) if x['doc_id']=='DOC-CREDIT-03'), '>10')")" \
  || bad "câu PHASES: top-4 không toàn tài liệu tín dụng: $c"
Q2="Ngưỡng rủi ro tín dụng nội bộ và cách tính điểm rủi ro khách hàng"
v=$(ks "$Q2" viewer 10 | py "' '.join(x['doc_id'] for x in d)")
a=$(ks "$Q2" analyst 10 | py "' '.join(x['doc_id'] for x in d)")
echo "  viewer : $v"; echo "  analyst: $a"
case " $v " in *" DOC-CREDIT-05 "*) bad "viewer thấy DOC-CREDIT-05 (analyst-only)";; *) ok "viewer KHÔNG thấy DOC-CREDIT-05";; esac
case " $a " in *" DOC-CREDIT-05 "*) ok "analyst thấy DOC-CREDIT-05";; *) bad "analyst không thấy DOC-CREDIT-05";; esac
r=$(ks "$Q2" research 10 | py "sorted({x['min_role'] for x in d})")
[ "$r" = "['viewer']" ] && ok "vai trò research chỉ thấy tài liệu viewer" || bad "research thấy min_role=$r"

# ------------------------------------------------------------------ 6. lineage
sec "6. lineage (OpenLineage RunEvent trên MinIO)"
ev=$(api "/lineage/events?limit=400")
for s in bronze silver contract gold publish; do
  c=$(echo "$ev" | py "f\"{sum(1 for e in d['events'] if e['job']['name']=='$s' and e['eventType']=='START')} {sum(1 for e in d['events'] if e['job']['name']=='$s' and e['eventType']=='COMPLETE')}\"")
  read -r cs cc <<<"$c"
  [ "${cs:-0}" -gt 0 ] && [ "${cc:-0}" -gt 0 ] && ok "$s: START=$cs COMPLETE=$cc" || bad "$s: START=$cs COMPLETE=$cc"
done
nf=$(echo "$ev" | py "sum(1 for e in d['events'] if e['job']['name']=='contract' and e['eventType']=='FAIL')")
[ "${nf:-0}" -gt 0 ] && ok "contract có $nf sự kiện FAIL (từ kịch bản 2)" || bad "không có sự kiện FAIL của contract"
rc=$(echo "$ev" | py "sum(1 for e in d['events'] for o in e['outputs'] if 'rowCount' in o['facets'].get('outputStatistics', {}))")
[ "${rc:-0}" -gt 0 ] && ok "$rc dataset đầu ra có outputStatistics.rowCount" || bad "không có rowCount"
chain=$(echo "$ev" | py "' -> '.join(next(f\"{x['namespace']}/{x['name']}\" for e in d['events'] if e['job']['name']==j and e['eventType']=='COMPLETE' for x in e[k]) for j,k in (('bronze','inputs'),('bronze','outputs'),('silver','outputs'),('gold','outputs'),('publish','outputs')))")
case "$chain" in kafka://*postgres://*) ok "chuỗi lineage: $chain";; *) bad "chuỗi lineage không đủ Kafka -> ... -> Postgres: '$chain'";; esac
echo "  mẫu (publish COMPLETE gần nhất):"
echo "$ev" | python3 -c "import sys,json
d=json.load(sys.stdin)
e=next(e for e in d['events'] if e['job']['name']=='publish' and e['eventType']=='COMPLETE')
print(json.dumps(e, ensure_ascii=False, indent=1))" 2>/dev/null | sed 's/^/    /' | head -40

# ------------------------------------------------------------------ 7. metrics
sec "7. metrics (Prometheus, không cần token)"
m=$(curl -s $PIPE/metrics)
for k in day28_pipeline_steps_total day28_pipeline_gold_version day28_pipeline_published_seconds day28_pipeline_cdc_delay_seconds \
         day28_pipeline_contract_violations_total day28_pipeline_quarantined_total day28_pipeline_docs_indexed; do
  echo "$m" | grep -q "^$k" && ok "$k" || bad "thiếu $k"
done
echo "$m" | grep -E '^day28_pipeline_(gold_version|cdc_delay_seconds|contract_violations_total|quarantined_total)' | sed 's/^/    /'

sec "kết quả: $pass PASS, $fail FAIL"
[ $fail -eq 0 ]
