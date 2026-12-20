#!/usr/bin/env bash
# S0 review of least-privilege FreeRADIUS database grants (audit finding N-02): proves on a THROW-AWAY MariaDB that the
# proposed minimal grants are enough for what FreeRADIUS does and nothing more. It changes nothing outside the test database:
# it makes a temporary user and drops it again. NEVER run it against production or a shared server.
#
#   bash tests/race_db_up.sh race_grants           # a fresh disposable database first
#   bash tests/check_freeradius_grants.sh race_grants
#
# Same environment variables as tests/race_db_up.sh (MARIADB_BIN_DIR, MARIADB_SOCKET). The statements below have the shape of
# the stock FreeRADIUS 3.2 queries (authorize check/reply, group lookups, accounting start / interim / stop, simultaneous-use
# check, post-auth log with the panel's extra columns, read_clients from nas). Before the grants are ever applied to a real
# server, compare them with that server's own queries.conf (see docs/FREERADIUS_DB_GRANTS_REVIEW.md, "Before applying").
set -uo pipefail
NAME="${1:-}"
[[ "$NAME" =~ ^race_[a-z0-9_]{1,40}$ ]] || { echo "the database name must look like race_something" >&2; exit 2; }
BIN="${MARIADB_BIN_DIR:-$(ls -d ~/mariadb-ci/mariadb-*/bin 2>/dev/null | head -n1)}"
SOCK="${MARIADB_SOCKET:-$HOME/mariadb-ci/mysql.sock}"
[[ -x "$BIN/mariadb" && -S "$SOCK" ]] || { echo "set MARIADB_BIN_DIR and MARIADB_SOCKET for the throw-away server" >&2; exit 2; }
ROOT_M="$BIN/mariadb --socket=$SOCK -uroot"
$ROOT_M "$NAME" -e "SELECT 1 FROM race_marker WHERE token = 'disposable-race-database'" >/dev/null 2>&1 \
  || { echo "refusing: $NAME has no disposable-race-database marker" >&2; exit 2; }

USER_="fr_min_test"; PASS_="fr-min-test-only"
$ROOT_M -e "DROP USER IF EXISTS '$USER_'@'localhost'; CREATE USER '$USER_'@'localhost' IDENTIFIED BY '$PASS_';"
if [[ "${GRANTS:-minimal}" == "current" ]]; then
  # what install.sh grants today (install.sh:394-395): all four row rights on the whole database. Used only to SHOW the
  # difference: every "refused" line below is expected to turn into FAIL (it worked) under these grants.
  $ROOT_M -e "GRANT SELECT, INSERT, UPDATE, DELETE ON \`$NAME\`.* TO '$USER_'@'localhost'; FLUSH PRIVILEGES;"
else
  # ---- the proposed minimal grants
  $ROOT_M -e "
  GRANT SELECT ON \`$NAME\`.radcheck      TO '$USER_'@'localhost';
  GRANT SELECT ON \`$NAME\`.radreply      TO '$USER_'@'localhost';
  GRANT SELECT ON \`$NAME\`.radusergroup  TO '$USER_'@'localhost';
  GRANT SELECT ON \`$NAME\`.radgroupcheck TO '$USER_'@'localhost';
  GRANT SELECT ON \`$NAME\`.radgroupreply TO '$USER_'@'localhost';
  GRANT SELECT ON \`$NAME\`.nas           TO '$USER_'@'localhost';
  GRANT SELECT, INSERT, UPDATE ON \`$NAME\`.radacct     TO '$USER_'@'localhost';
  GRANT INSERT ON \`$NAME\`.radpostauth   TO '$USER_'@'localhost';
  FLUSH PRIVILEGES;"
fi

U="$BIN/mariadb --socket=$SOCK -u$USER_ -p$PASS_ $NAME"
fail=0
allow() {  # a statement FreeRADIUS needs: must succeed
  if $U -e "$2" >/dev/null 2>/tmp/grants.err; then echo "  ok   allowed  $1"; else echo "  FAIL allowed  $1 -> $(head -c 160 /tmp/grants.err)"; fail=1; fi; }
deny() {   # a statement that must be refused
  if $U -e "$2" >/dev/null 2>/tmp/grants.err; then echo "  FAIL refused  $1 (it worked)"; fail=1; else echo "  ok   refused  $1"; fi; }

echo "== what FreeRADIUS does"
allow "authorize: check items"       "SELECT id, username, attribute, value, op FROM radcheck WHERE username = 'x' ORDER BY id"
allow "authorize: reply items"       "SELECT id, username, attribute, value, op FROM radreply WHERE username = 'x' ORDER BY id"
allow "group membership"             "SELECT groupname FROM radusergroup WHERE username = 'x' ORDER BY priority"
allow "group check and reply"        "SELECT id, groupname, attribute, value, op FROM radgroupcheck WHERE groupname = 'g' UNION ALL SELECT id, groupname, attribute, value, op FROM radgroupreply WHERE groupname = 'g'"
allow "read_clients from nas"        "SELECT id, nasname, shortname, type, secret FROM nas"
allow "accounting start"             "INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime) VALUES ('s1', 'u-grants-1', 'x', '10.0.0.1', NOW())"
allow "accounting interim and stop"  "UPDATE radacct SET acctupdatetime = NOW(), acctsessiontime = 60, acctinputoctets = 1, acctoutputoctets = 2 WHERE acctuniqueid = 'u-grants-1'"
allow "simultaneous-use check"       "SELECT COUNT(*) FROM radacct WHERE username = 'x' AND acctstoptime IS NULL"
allow "post-auth log (extra columns, trigger runs)" "INSERT INTO radpostauth (username, pass, reply, authdate, reason, nas_ip, mac) VALUES ('x', 'p', 'Access-Reject', NOW(), 'r', '10.0.0.1', 'aa')"
echo "== what FreeRADIUS must NOT be able to do (the panel's money, staff and settings tables)"
deny "read payments"                 "SELECT COUNT(*) FROM payments"
deny "write payments"                "UPDATE payments SET amount = amount WHERE id = 0"
deny "read staff password hashes"    "SELECT password_hash FROM panel_admins LIMIT 1"
deny "write balances"                "UPDATE panel_admins SET balance = balance WHERE id = 0"
deny "write customer balances"       "UPDATE subscribers SET balance = balance WHERE id = 0"
deny "write ledgers"                 "INSERT INTO user_ledger (user_id, amount) VALUES (0, 0)"
deny "read settings (keys, tokens)"  "SELECT svalue FROM settings LIMIT 1"
deny "delete audit log"              "DELETE FROM audit_log WHERE id = 0"
deny "change customer passwords"     "UPDATE radcheck SET value = value WHERE id = 0"
deny "delete login rows"             "DELETE FROM radcheck WHERE id = 0"
deny "change the schema"             "CREATE TABLE fr_min_scratch (a INT)"
$ROOT_M "$NAME" -e "DELETE FROM radacct WHERE acctuniqueid = 'u-grants-1'; DELETE FROM radpostauth WHERE username = 'x' AND reason = 'r'" 2>/dev/null
$ROOT_M -e "DROP USER IF EXISTS '$USER_'@'localhost';"
rm -f /tmp/grants.err
if [[ $fail -eq 0 ]]; then echo "== the minimal grants are enough for FreeRADIUS and refuse everything else tested"; else echo "== SOME GRANT CHECKS FAILED"; fi
exit $fail
