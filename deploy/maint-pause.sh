#!/usr/bin/env bash
# ---------------------------------------------------------------------------
#  E17: the maintenance job (isp-panel-maint, a timer every 5 minutes) must not run OLD code while an update swaps the code and the
#  schema. maint_pause stops the timer and waits until a run in progress has finished (the service is a oneshot: `systemctl stop` waits
#  for it); maint_resume starts the timer again. update.sh pauses right before the swap and resumes on EVERY way out (a trap), so a failed
#  or rolled-back update never leaves maintenance switched off. Sourced by update.sh; tested by tests/test_maint_pause.sh.
# ---------------------------------------------------------------------------
MAINT_TIMER=isp-panel-maint.timer
MAINT_SERVICE=isp-panel-maint.service
MAINT_PAUSED=0

maint_pause() {
  MAINT_PAUSED=1
  systemctl stop "$MAINT_TIMER" 2>/dev/null || true
  systemctl stop "$MAINT_SERVICE" 2>/dev/null || true
  local i
  for ((i = 0; i < ${MAINT_WAIT:-120}; i++)); do
    if ! systemctl is-active --quiet "$MAINT_SERVICE"; then return 0; fi
    sleep 1
  done
  return 1
}

maint_resume() {
  [[ "$MAINT_PAUSED" == "1" ]] || return 0
  MAINT_PAUSED=0
  systemctl start "$MAINT_TIMER" 2>/dev/null || true
  return 0
}
