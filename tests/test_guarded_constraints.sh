#!/usr/bin/env bash
# Execution test of deploy/guarded-constraints.sh on a DISPOSABLE database (race_constraints) of the local test MariaDB.
#   bash tests/test_guarded_constraints.sh          (from the repository root, in WSL where ~/mariadb-ci runs)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
B=/home/rajib/mariadb-ci/mariadb-10.11.10-linux-systemd-x86_64/bin
SOCK=/home/rajib/mariadb-ci/mysql.sock
DB=race_constraints
W="$(mktemp -d)"; trap 'rm -rf "$W"; $B/mariadb --socket=$SOCK -uroot -e "DROP DATABASE IF EXISTS $DB" 2>/dev/null' EXIT
mkdir -p "$W/bin"
cat > "$W/bin/mariadb" <<EOF
#!/usr/bin/env bash
exec $B/mariadb --socket=$SOCK -uroot "\$@"
EOF
chmod +x "$W/bin/mariadb"; export PATH="$W/bin:$PATH"
M="$B/mariadb --socket=$SOCK -uroot"
fail=0; ok() { echo "PASS  $*"; }; bad() { echo "FAIL  $*"; fail=1; }
$M -e "DROP DATABASE IF EXISTS $DB; CREATE DATABASE $DB CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci" || exit 2
$M $DB < /home/rajib/mariadb-ci/freeradius-schema.sql && $M $DB < "$ROOT/sql/panel_schema.sql" || exit 2

echo "== 1. a topup of 0 breaks its constraint: it waits, the others are added, the exit code is 0"
$M $DB -e "INSERT INTO topups (user_id, amount, fee, token, payment_id, status) VALUES (1,0,0,'t0','p0','pending')"
out=$(DB_NAME=$DB bash "$ROOT/deploy/guarded-constraints.sh"); rc=$?
echo "$out" | sed 's/^/    /'
[[ $rc == 0 ]] && ok "exit code 0" || bad "exit code $rc"
echo "$out" | grep -q "^WAIT  chk_topups_amount on topups: 1 row" && ok "the zero top-up is named and counted" || bad "no WAIT line for topups"
echo "$out" | grep -q "^ADD   chk_collections_amount" && ok "a clean table got its constraint" || bad "collections constraint not added"
echo "$out" | grep -q "^ADD   fk_void_lines_void" && ok "the foreign key was added" || bad "foreign key not added"
$M $DB -e "INSERT INTO collections (receipt_no, subscriber_id, username, collector_id, amount, method, status) VALUES ('CR-X',1,'x',1,0,'cash','posted')" 2>/dev/null && bad "a zero collection was accepted" || ok "a zero collection is refused by the database"
$M $DB -e "INSERT INTO void_lines (void_id, table_name, row_id, amount, effect) VALUES (987654,'payments',1,1,'e')" 2>/dev/null && bad "a void line without a void was accepted" || ok "a void line without a void is refused"
$M $DB -e "INSERT INTO topups (user_id, amount, fee, token, payment_id, status) VALUES (1,0,0,'t1','p1','pending')" 2>/dev/null && ok "the waiting constraint is not on yet (old behaviour kept)" || bad "topups already refuse zero"

echo "== 2. the bad row is fixed: the waiting constraint is added; a third run changes nothing"
$M $DB -e "DELETE FROM topups WHERE amount = 0"
out=$(DB_NAME=$DB bash "$ROOT/deploy/guarded-constraints.sh"); rc=$?
echo "$out" | grep -q "^ADD   chk_topups_amount" && ok "the topups constraint is added once its rows are clean" || bad "topups constraint still waiting"
out=$(DB_NAME=$DB bash "$ROOT/deploy/guarded-constraints.sh")
[[ "$(echo "$out" | grep -c '^ok    ')" == 7 ]] && ok "every constraint reports 'already there'" || bad "third run: $out"
$M $DB -e "INSERT INTO topups (user_id, amount, fee, token, payment_id, status) VALUES (1,0,0,'t2','p2','pending')" 2>/dev/null && bad "a zero top-up was accepted" || ok "a zero top-up is refused now"

echo "== 3. a database that cannot be read: skipped, exit code 0 (the update must go on)"
out=$(DB_NAME=no_such_db_here bash "$ROOT/deploy/guarded-constraints.sh"); rc=$?
[[ $rc == 0 ]] && ok "exit code 0 on an unreadable database" || bad "exit code $rc"
echo "$out" | grep -q "^SKIP" && ok "the problem is printed" || bad "nothing printed"
(( fail )) && { echo "RESULT: FAILED"; exit 1; }; echo "RESULT: all passed"
