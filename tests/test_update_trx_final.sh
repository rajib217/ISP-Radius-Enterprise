#!/usr/bin/env bash
# Execution test of deploy/trx-registry-final.sh (the stop / prove / scan / gate / start sequence of update.sh) on a DISPOSABLE database
# (race_updfinal) of the local test MariaDB, with stand-ins for systemctl and pgrep. It never touches a real service or production.
#   bash tests/test_update_trx_final.sh          (run from the repository root, in WSL where ~/mariadb-ci runs)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
B=/home/rajib/mariadb-ci/mariadb-10.11.10-linux-systemd-x86_64/bin
SOCK=/home/rajib/mariadb-ci/mysql.sock
DB=race_updfinal
W="$(mktemp -d)"; trap 'rm -rf "$W"; $B/mariadb --socket=$SOCK -uroot -e "DROP DATABASE IF EXISTS $DB; DROP USER IF EXISTS updfinal_probe@localhost" 2>/dev/null' EXIT
mkdir -p "$W/bin"
cat > "$W/bin/mariadb" <<EOF
#!/usr/bin/env bash
echo "mariadb \$*" >> "$W/log"
exec $B/mariadb --socket=$SOCK -uroot "\$@"
EOF
cat > "$W/bin/systemctl" <<EOF
#!/usr/bin/env bash
echo "systemctl \$*" >> "$W/log"
case "\$1" in
  stop) shift; for u in "\$@"; do rm -f "$W/active_\$u"; done
        [[ -x "$W/stop_hook" ]] && "$W/stop_hook" ;;           # an old request that finishes while the service drains
  start) shift; for u in "\$@"; do touch "$W/active_\$u"; done ;;
  is-active) shift; [[ "\$1" == --quiet ]] && shift; [[ -e "$W/active_\$1" ]]; exit \$? ;;
esac
exit 0
EOF
cat > "$W/bin/pgrep" <<EOF
#!/usr/bin/env bash
[[ -e "$W/proc_alive" ]]
EOF
chmod +x "$W/bin/"*
export PATH="$W/bin:$PATH"
M="$B/mariadb --socket=$SOCK -uroot"
fail=0; ok() { echo "PASS  $*"; }; bad() { echo "FAIL  $*"; fail=1; }
fresh() {   # a disposable database with the panel schema (first pass done)
  $M -e "DROP DATABASE IF EXISTS $DB; CREATE DATABASE $DB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci" || exit 2
  $M $DB < /home/rajib/mariadb-ci/freeradius-schema.sql && $M $DB < "$ROOT/sql/panel_schema.sql" || exit 2
  $M $DB -e "INSERT INTO topups (user_id,amount,fee,token,payment_id,status) VALUES (1,500,0,'t1','p1','pending')"   # pending when the first pass went by
  $M $DB < "$ROOT/sql/panel_schema.sql"                                                                                 # first pass: its mark moves past the pending row
  : > "$W/log"; rm -f "$W/stop_hook" "$W/proc_alive" "$W"/active_*
  for u in isp-panel isp-panel-gsm isp-panel-sender isp-panel-noc; do touch "$W/active_$u.service"; done; touch "$W/active_isp-panel-maint.timer"
}
export DB_NAME=$DB SCHEMA_FILE="$ROOT/sql/panel_schema.sql" VERIFY_FILE="$ROOT/deploy/verify-trx-claims.sql" PANEL_USER=updfinal_probe TRX_WAIT=4
source "$ROOT/deploy/trx-registry-final.sh"

echo "== 1. the normal run: an old request finishes DURING the stop and books a payment; the final pass must still give it its claim"
fresh
cat > "$W/stop_hook" <<EOF
#!/usr/bin/env bash
$M $DB -e "UPDATE topups SET status='completed', trx_id='LATE000001' WHERE token='t1'"
EOF
chmod +x "$W/stop_hook"
trx_registry_finalize; rc=$?
[[ $rc == 0 ]] && ok "returns 0" || bad "returned $rc"
[[ "$($M -N $DB -e "SELECT source, source_id FROM trx_claims WHERE trx_norm='LATE000001'")" == $'topup\t1' ]] && ok "the late booking has its claim" || bad "the late booking has no claim"
[[ "$($M -N $DB -e "SELECT COUNT(*) FROM settings WHERE skey='trx_registry_final'")" == 1 ]] && ok "the done-mark is written after the gate" || bad "no done-mark"
last_stop=$(grep -n "^systemctl stop" "$W/log" | tail -1 | cut -d: -f1); first_scan=$(grep -n "DELETE FROM settings" "$W/log" | head -1 | cut -d: -f1)
(( last_stop < first_scan )) && ok "every stop comes before the scan (line $last_stop < $first_scan)" || bad "the scan started before the services were stopped"
head -3 "$W/log" | grep -q "isp-panel-maint.timer" && ok "the maintenance timer is stopped first" || bad "the timer was not stopped first"
grep -q "^systemctl start" "$W/log" && bad "trx_registry_finalize started a service (only the caller does, after success)" || ok "nothing is started by the pass itself"
trx_start_all; [[ -e "$W/active_isp-panel.service" && -e "$W/active_isp-panel-maint.timer" ]] && ok "trx_start_all starts the services and the timer" || bad "services not started"

echo "== 2. a worker process of the old code is still alive: stop everything, scan nothing"
fresh; touch "$W/proc_alive"
trx_registry_finalize; rc=$?
[[ $rc == 12 ]] && ok "returns 12" || bad "returned $rc"
grep -q "DELETE FROM settings" "$W/log" && bad "the scan ran with a live worker" || ok "no scan"
[[ "$($M -N $DB -e "SELECT COUNT(*) FROM settings WHERE skey='trx_registry_final'")" == 0 ]] && ok "no done-mark" || bad "done-mark written"

echo "== 3. an old worker's database connection is still busy: refuse"
fresh
( mariadb -N -e "SELECT 1" >/dev/null; $B/mariadb --socket=$SOCK -uroot -e "SELECT SLEEP(1)" >/dev/null ) 2>/dev/null
$B/mariadb --socket=$SOCK -uroot -e "CREATE USER IF NOT EXISTS 'updfinal_probe'@'localhost' IDENTIFIED BY 'probe'; GRANT ALL ON $DB.* TO 'updfinal_probe'@'localhost'" 2>/dev/null
$B/mariadb --socket=$SOCK -uupdfinal_probe -pprobe -e "SELECT SLEEP(12)" >/dev/null 2>&1 &
sp=$!; sleep 1
trx_registry_finalize; rc=$?
[[ $rc == 12 ]] && ok "returns 12 while a panel-user query is running" || bad "returned $rc"
grep -q "DELETE FROM settings" "$W/log" && bad "the scan ran with a busy connection" || ok "no scan"
wait $sp 2>/dev/null
trx_registry_finalize; rc=$?
[[ $rc == 0 ]] && ok "after the connection is gone it passes (returns $rc)" || bad "still refused: $rc"

echo "== 4. the gate finds a booked TrxID without a claim: stop with 16 and no done-mark"
fresh
cat > "$W/gate_fail.sql" <<'EOF'
SELECT 'topups' AS source, 99 AS source_id, 'GAPTRX00001' AS trx_norm, NOW() AS created_at;
EOF
VERIFY_FILE="$W/gate_fail.sql" trx_registry_finalize 2>/dev/null; rc=$?
[[ $rc == 16 ]] && ok "returns 16" || bad "returned $rc"
[[ "$($M -N $DB -e "SELECT COUNT(*) FROM settings WHERE skey='trx_registry_final'")" == 0 ]] && ok "no done-mark" || bad "done-mark written after a failed gate"

echo "== 5. the gate script itself cannot run: stop with 15"
fresh
VERIFY_FILE="$W/does_not_exist.sql" trx_registry_finalize 2>/dev/null; rc=$?
[[ $rc == 15 ]] && ok "returns 15" || bad "returned $rc"

echo "== 6. the schema pass fails: stop with 14"
fresh
SCHEMA_FILE="$W/broken.sql"; echo "THIS IS NOT SQL;" > "$W/broken.sql"
SCHEMA_FILE="$W/broken.sql" trx_registry_finalize 2>/dev/null; rc=$?
[[ $rc == 14 ]] && ok "returns 14" || bad "returned $rc"
(( fail )) && { echo "RESULT: FAILED"; exit 1; }; echo "RESULT: all passed"
