#!/usr/bin/env bash
# ---------------------------------------------------------------------------
#  TrxID registry: the final pass of the release that creates it (S5). Sourced by update.sh; also run by tests/test_update_trx_final.sh
#  against a disposable database with stand-ins for systemctl / pgrep / mariadb.
#
#  Why it stops the panel: a payment booked by OLD code (a web worker finishing a request, the SMS modem service, the maintenance
#  timer that settles bKash payments) has no claim. A fixed wait does not prove those writers are gone, so this stops every service
#  that can book money, PROVES they are gone (unit state, process list, database connections), and only then scans everything again
#  and runs the gate (deploy/verify-trx-claims.sql). The new code is started after that, never before. Any failure returns non-zero
#  and the caller puts the previous code back; nothing is half-applied (the scan only adds claims; the old code ignores them).
#
#  Needs: DB_NAME, PANEL_USER (may be empty), SCHEMA_FILE, VERIFY_FILE. Optional: TRX_WAIT (seconds to wait for the writers, 150).
#  Return codes: 11 a service could not be stopped, 12 a writer is still alive after TRX_WAIT, 13 the mark reset failed,
#  14 the schema pass failed, 15 the gate could not run, 16 booked TrxIDs without a claim remain, 17 the done-mark could not be written.
# ---------------------------------------------------------------------------
TRX_WRITER_UNITS=(isp-panel.service isp-panel-gsm.service isp-panel-sender.service isp-panel-noc.service)
TRX_MAINT_UNITS=(isp-panel-maint.timer isp-panel-maint.service)

trx_writers_gone() {
  local u n
  for u in "${TRX_WRITER_UNITS[@]}" isp-panel-maint.service; do
    if systemctl is-active --quiet "$u"; then return 1; fi
  done
  if pgrep -f 'gunicorn.*app:app|/gsmd\.py|/maintenance\.py|/sender\.py|/noc\.py' >/dev/null 2>&1; then return 1; fi
  if [[ -n "${PANEL_USER:-}" ]]; then
    n=$(mariadb -N -e "SELECT COUNT(*) FROM information_schema.processlist WHERE user='${PANEL_USER}' AND command <> 'Sleep'" 2>/dev/null) || return 1
    [[ "$n" == "0" ]] || return 1
  fi
  return 0
}

trx_stop_writers() {
  # the timer first (no new maintenance run), then every unit; `systemctl stop` waits until the unit has stopped: the web service
  # gets SIGTERM, finishes its requests (gunicorn graceful timeout 120 s) and systemd kills what is left at its stop timeout. A killed
  # request's open transaction is rolled back by MariaDB when its connection closes, so nothing is half-booked.
  systemctl stop isp-panel-maint.timer || return 11
  systemctl stop isp-panel-maint.service || return 11
  systemctl stop "${TRX_WRITER_UNITS[@]}" || return 11
  local i
  for ((i = 0; i < ${TRX_WAIT:-150}; i++)); do
    if trx_writers_gone; then return 0; fi
    sleep 1
  done
  return 12
}

trx_start_all() {
  systemctl start "${TRX_WRITER_UNITS[@]}"
  systemctl start isp-panel-maint.timer
}

trx_registry_finalize() {
  local rc out gap
  trx_stop_writers; rc=$?
  (( rc == 0 )) || return "$rc"
  mariadb "$DB_NAME" -e "DELETE FROM settings WHERE skey LIKE 'trx_backfill\\_%'" || return 13
  mariadb "$DB_NAME" <"$SCHEMA_FILE" || return 14
  out=$(mariadb -N "$DB_NAME" <"$VERIFY_FILE") || return 15
  gap=$(printf '%s\n' "$out" | sed '/^$/d' | wc -l)
  if (( gap != 0 )); then
    printf '%s\n' "$out" | head -n 10 >&2
    return 16
  fi
  mariadb "$DB_NAME" -e "INSERT INTO settings (skey, svalue) VALUES ('trx_registry_final', NOW()) ON DUPLICATE KEY UPDATE svalue = NOW()" || return 17
  return 0
}
