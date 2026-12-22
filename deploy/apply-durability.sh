#!/usr/bin/env bash
# ---------------------------------------------------------------------------
#  E9 (decision D17): a server installed before the fix still runs innodb_flush_log_at_trx_commit = 2 (the last second of saved
#  payments can be lost in a power cut). This sets it to 1 on the RUNNING database (a dynamic variable: no restart) and in the
#  config file so a restart keeps it. Already 1 -> nothing. It NEVER fails the update: any problem is printed, exit code 0.
#     DB_NAME=radius bash deploy/apply-durability.sh        (as root; `mariadb` through its socket)
#     CNF=/etc/mysql/mariadb.conf.d/99-isp-radius.cnf       (the file the installer wrote; DURABILITY_DRY=1 only reports)
# ---------------------------------------------------------------------------
set -u
CNF="${CNF:-/etc/mysql/mariadb.conf.d/99-isp-radius.cnf}"
KEY=innodb_flush_log_at_trx_commit
cur=$(mariadb -N -e "SELECT @@GLOBAL.$KEY" 2>/dev/null) || { echo "SKIP  durability: the database setting cannot be read"; exit 0; }
if [[ "$cur" == "1" ]]; then
  echo "ok    durability: $KEY is already 1"
else
  if [[ "${DURABILITY_DRY:-0}" == "1" ]]; then echo "WAIT  durability: $KEY is $cur (a power cut can lose the last second of saved payments); dry run, not changed"; exit 0; fi
  if mariadb -e "SET GLOBAL $KEY = 1" 2>/dev/null; then echo "SET   durability: $KEY was $cur, now 1 on the running database"; else echo "SKIP  durability: SET GLOBAL failed"; exit 0; fi
fi
# the file, so a restart of MariaDB keeps it (only the line the installer wrote; nothing else in the file is touched)
if [[ ! -f "$CNF" ]]; then echo "WAIT  durability: $CNF does not exist; put '$KEY = 1' under [mysqld] in your MariaDB config yourself"; exit 0; fi
if grep -Eq "^[[:space:]]*$KEY[[:space:]]*=[[:space:]]*1[[:space:]]*(#.*)?$" "$CNF"; then echo "ok    durability: $CNF already says 1"; exit 0; fi
if grep -Eq "^[[:space:]]*$KEY[[:space:]]*=" "$CNF"; then
  sed -i -E "s/^[[:space:]]*$KEY[[:space:]]*=.*/$KEY = 1/" "$CNF" && echo "FILE  durability: $CNF now says 1" || echo "SKIP  durability: could not edit $CNF"
elif grep -Eq "^\[mysqld\]" "$CNF"; then
  sed -i -E "0,/^\[mysqld\]/s//[mysqld]\n$KEY = 1/" "$CNF" && echo "FILE  durability: $KEY = 1 added to $CNF" || echo "SKIP  durability: could not edit $CNF"
else
  echo "WAIT  durability: $CNF has no [mysqld] section; add '$KEY = 1' yourself"
fi
exit 0
