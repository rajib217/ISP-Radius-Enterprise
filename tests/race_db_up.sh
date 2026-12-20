#!/usr/bin/env bash
# Make a fresh, disposable test database for the money-integrity tests (tests/test_money_integrity.py) and the password tests.
#
#   bash tests/race_db_up.sh race_a1            # from the repository folder, on the machine that runs the throw-away MariaDB
#
# It needs the root access of a THROW-AWAY MariaDB on this machine (never production, never a shared database):
#   MARIADB_BIN_DIR   folder with mariadb and mariadb-dump   (default: the portable copy in ~/mariadb-ci)
#   MARIADB_SOCKET    socket of that server                  (default: ~/mariadb-ci/mysql.sock)
#   FR_SCHEMA         FreeRADIUS schema.sql                  (default: ~/mariadb-ci/freeradius-schema.sql)
#   PANEL_DB_USER     user that gets rights on the database  (default: radius_panel)
# The database name must start with race_. The script drops it first if it exists, loads the FreeRADIUS schema and
# sql/panel_schema.sql, and writes the marker table that the tests insist on before they touch anything.
set -euo pipefail
NAME="${1:-}"
[[ "$NAME" =~ ^race_[a-z0-9_]{1,40}$ ]] || { echo "the database name must look like race_something" >&2; exit 2; }
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN="${MARIADB_BIN_DIR:-$(ls -d ~/mariadb-ci/mariadb-*/bin 2>/dev/null | head -n1)}"
SOCK="${MARIADB_SOCKET:-$HOME/mariadb-ci/mysql.sock}"
FRS="${FR_SCHEMA:-$HOME/mariadb-ci/freeradius-schema.sql}"
USER_="${PANEL_DB_USER:-radius_panel}"
[[ -x "$BIN/mariadb" && -S "$SOCK" && -f "$FRS" ]] || { echo "set MARIADB_BIN_DIR, MARIADB_SOCKET and FR_SCHEMA for the throw-away server" >&2; exit 2; }
# a second guard: this must be a local, disposable server (a socket on this machine, no TCP host given)
M="$BIN/mariadb --socket=$SOCK -uroot"
$M -e "DROP DATABASE IF EXISTS \`$NAME\`; CREATE DATABASE \`$NAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
       GRANT ALL ON \`$NAME\`.* TO '$USER_'@'%'; FLUSH PRIVILEGES;"
$M "$NAME" < "$FRS"
$M "$NAME" < "$REPO/sql/panel_schema.sql"
$M "$NAME" -e "CREATE TABLE race_marker (token VARCHAR(64) NOT NULL, made_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP) ENGINE=InnoDB;
               INSERT INTO race_marker (token) VALUES ('disposable-race-database');"
echo "ready: $NAME ($($M -N -e "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='$NAME'") tables, $($M -N -e 'SELECT VERSION()'))"
