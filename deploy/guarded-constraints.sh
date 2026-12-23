#!/usr/bin/env bash
# ---------------------------------------------------------------------------
#  S7 (decision D-S7-2): database constraints, added only where the data is clean. For each constraint: already there -> nothing;
#  rows that would break it (the count of deploy/scan-integrity.sql) -> WAIT, with the number; none -> ALTER TABLE ... ADD CONSTRAINT.
#  It NEVER fails the update: any problem is printed and skipped, exit code 0. Run by update.sh and install.sh after the schema.
#     DB_NAME=radius bash deploy/guarded-constraints.sh        (as root, `mariadb` through its socket)
# ---------------------------------------------------------------------------
set -u
DB="${DB_NAME:-radius}"
M() { mariadb "$DB" "$@"; }

add() {   # name table "constraint clause" "SQL counting the rows that break it"
  local name="$1" table="$2" clause="$3" viol="$4" have n
  have=$(M -N -e "SELECT COUNT(*) FROM information_schema.table_constraints WHERE constraint_schema = DATABASE() AND table_name = '$table' AND constraint_name = '$name'" 2>/dev/null) || have=""
  if [[ "$have" == "1" ]]; then echo "ok    $name (already there)"; return 0; fi
  if [[ -z "$have" ]]; then echo "SKIP  $name: the table $table cannot be read"; return 0; fi
  n=$(M -N -e "$viol" 2>/dev/null) || { echo "SKIP  $name: the check query failed"; return 0; }
  if [[ "$n" != "0" ]]; then echo "WAIT  $name on $table: $n row(s) break it (list them: mariadb $DB < deploy/scan-integrity.sql)"; return 0; fi
  if M -e "ALTER TABLE \`$table\` ADD CONSTRAINT \`$name\` $clause" 2>/dev/null; then echo "ADD   $name on $table"; else echo "SKIP  $name: the ALTER failed"; fi
  return 0
}

add chk_collections_amount collections "CHECK (amount > 0)" "SELECT COUNT(*) FROM collections WHERE amount <= 0"
add chk_topups_amount topups "CHECK (amount > 0)" "SELECT COUNT(*) FROM topups WHERE amount <= 0"
add chk_portal_amount portal_payments "CHECK (amount > 0)" "SELECT COUNT(*) FROM portal_payments WHERE amount <= 0"
add chk_sms_amount sms_payments "CHECK (amount > 0)" "SELECT COUNT(*) FROM sms_payments WHERE amount <= 0"
add chk_payments_amount payments "CHECK (amount >= 0)" "SELECT COUNT(*) FROM payments WHERE amount < 0"
add fk_void_lines_void void_lines "FOREIGN KEY (void_id) REFERENCES payment_voids (id)" "SELECT COUNT(*) FROM void_lines l LEFT JOIN payment_voids v ON v.id = l.void_id WHERE v.id IS NULL"
add fk_credits_payment payment_credits "FOREIGN KEY (payment_id) REFERENCES payments (id)" "SELECT COUNT(*) FROM payment_credits c LEFT JOIN payments p ON p.id = c.payment_id WHERE p.id IS NULL"
exit 0
