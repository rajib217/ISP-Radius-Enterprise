#!/usr/bin/env bash
# Execution test of deploy/apply-durability.sh on the DISPOSABLE local test MariaDB (WSL, ~/mariadb-ci). It changes the global
# innodb_flush_log_at_trx_commit of that test server and puts the old value back at the end.
#   bash tests/test_apply_durability.sh          (from the repository root)
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
B=/home/rajib/mariadb-ci/mariadb-10.11.10-linux-systemd-x86_64/bin
SOCK=/home/rajib/mariadb-ci/mysql.sock
W="$(mktemp -d)"
M="$B/mariadb --socket=$SOCK -uroot"
OLD=$($M -N -e "SELECT @@GLOBAL.innodb_flush_log_at_trx_commit")
trap 'rm -rf "$W"; $M -e "SET GLOBAL innodb_flush_log_at_trx_commit = $OLD" 2>/dev/null' EXIT
mkdir -p "$W/bin"
printf '#!/usr/bin/env bash\nexec %s --socket=%s -uroot "$@"\n' "$B/mariadb" "$SOCK" > "$W/bin/mariadb"; chmod +x "$W/bin/mariadb"; export PATH="$W/bin:$PATH"
fail=0; ok() { echo "PASS  $*"; }; bad() { echo "FAIL  $*"; fail=1; }
val() { $M -N -e "SELECT @@GLOBAL.innodb_flush_log_at_trx_commit"; }
export CNF="$W/99-isp-radius.cnf"

echo "== 1. a server still on 2, the installer's file says 2: both become 1"
printf '[mysqld]\nskip-name-resolve\ninnodb_flush_log_at_trx_commit = 2\ninnodb_io_capacity = 1000\n' > "$CNF"
$M -e "SET GLOBAL innodb_flush_log_at_trx_commit = 2"
out=$(bash "$ROOT/deploy/apply-durability.sh"); rc=$?
echo "$out" | sed 's/^/    /'
[[ $rc == 0 ]] && ok "exit code 0" || bad "exit code $rc"
[[ "$(val)" == 1 ]] && ok "the running database is 1" || bad "running value is $(val)"
grep -q "^innodb_flush_log_at_trx_commit = 1$" "$CNF" && ok "the file line is 1" || bad "file: $(cat "$CNF")"
grep -q "^skip-name-resolve$" "$CNF" && grep -q "^innodb_io_capacity = 1000$" "$CNF" && ok "the other lines are untouched" || bad "other lines changed"

echo "== 2. a second run changes nothing"
cp "$CNF" "$W/before"; out=$(bash "$ROOT/deploy/apply-durability.sh")
echo "$out" | grep -q "^ok    durability: innodb_flush_log_at_trx_commit is already 1" && ok "reported as already 1" || bad "second run: $out"
cmp -s "$CNF" "$W/before" && ok "the file is byte-for-byte the same" || bad "the file changed"

echo "== 3. dry run reports and changes nothing"
$M -e "SET GLOBAL innodb_flush_log_at_trx_commit = 0"
out=$(DURABILITY_DRY=1 bash "$ROOT/deploy/apply-durability.sh")
echo "$out" | grep -q "^WAIT" && [[ "$(val)" == 0 ]] && ok "dry run: reported, still 0" || bad "dry run: $out / $(val)"

echo "== 4. the file has no line for it: one is added under [mysqld]; a missing file only gets a message"
printf '[mysqld]\nskip-name-resolve\n' > "$CNF"
bash "$ROOT/deploy/apply-durability.sh" >/dev/null
grep -q "^innodb_flush_log_at_trx_commit = 1$" "$CNF" && grep -q "^skip-name-resolve$" "$CNF" && ok "the line was added, the old one kept" || bad "file: $(cat "$CNF")"
rm -f "$CNF"; $M -e "SET GLOBAL innodb_flush_log_at_trx_commit = 2"
out=$(bash "$ROOT/deploy/apply-durability.sh"); rc=$?
[[ $rc == 0 && "$(val)" == 1 ]] && echo "$out" | grep -q "^WAIT  durability: .* does not exist" && ok "no file: the running value is set, the file is left to the operator, exit 0" || bad "no file: rc=$rc $out"

echo "== 5. a database that cannot be read: skipped, exit code 0"
printf '#!/usr/bin/env bash\nexit 1\n' > "$W/bin/mariadb"
out=$(bash "$ROOT/deploy/apply-durability.sh"); rc=$?
[[ $rc == 0 ]] && echo "$out" | grep -q "^SKIP" && ok "printed and skipped, exit 0" || bad "rc=$rc $out"
(( fail )) && { echo "RESULT: FAILED"; exit 1; }; echo "RESULT: all passed"
