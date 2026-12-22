#!/usr/bin/env bash
# Execution test of deploy/maint-pause.sh with a stand-in systemctl (no real service is touched).   bash tests/test_maint_pause.sh
set -u
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
W="$(mktemp -d)"; trap 'rm -rf "$W"' EXIT
mkdir -p "$W/bin"
cat > "$W/bin/systemctl" <<EOF
#!/usr/bin/env bash
echo "systemctl \$*" >> "$W/log"
case "\$1" in
  stop)  shift; for u in "\$@"; do [[ -e "$W/stuck_\$u" ]] || rm -f "$W/active_\$u"; done ;;
  start) shift; for u in "\$@"; do touch "$W/active_\$u"; done ;;
  is-active) shift; [[ "\$1" == --quiet ]] && shift; [[ -e "$W/active_\$1" ]]; exit \$? ;;
esac
exit 0
EOF
chmod +x "$W/bin/systemctl"; export PATH="$W/bin:$PATH"
source "$ROOT/deploy/maint-pause.sh"
fail=0; ok() { echo "PASS  $*"; }; bad() { echo "FAIL  $*"; fail=1; }
reset() { : > "$W/log"; rm -f "$W"/active_* "$W"/stuck_*; touch "$W/active_isp-panel-maint.timer" "$W/active_isp-panel-maint.service"; MAINT_PAUSED=0; }

echo "== 1. a run is in progress: the timer is stopped first, the run is waited for, then the update may go on"
reset
maint_pause; rc=$?
[[ $rc == 0 ]] && ok "pause returns 0" || bad "pause returned $rc"
[[ "$(sed -n 1p "$W/log")" == "systemctl stop isp-panel-maint.timer" ]] && ok "the timer is stopped first" || bad "first call: $(sed -n 1p "$W/log")"
[[ ! -e "$W/active_isp-panel-maint.service" ]] && ok "the service is not running when pause returns" || bad "the service still runs"
maint_resume
[[ -e "$W/active_isp-panel-maint.timer" ]] && ok "resume starts the timer again" || bad "timer not started"
n=$(grep -c "start" "$W/log"); maint_resume; [[ "$(grep -c start "$W/log")" == "$n" ]] && ok "a second resume does nothing" || bad "second resume started it again"

echo "== 2. the run does not stop within the wait: pause fails, and the exit trap still switches maintenance back on"
reset; touch "$W/stuck_isp-panel-maint.service"
( MAINT_WAIT=3; trap maint_resume EXIT; maint_pause; echo "pause rc=$?" > "$W/rc" )
grep -q "pause rc=1" "$W/rc" && ok "pause returns 1 when the run will not stop" || bad "rc: $(cat "$W/rc")"
[[ -e "$W/active_isp-panel-maint.timer" ]] && ok "the trap started the timer on the way out" || bad "timer left stopped"

echo "== 3. update.sh wires it in before the swap, with the trap"
awk '/maint_pause/{p=NR} /Switching to the new code/{s=NR} /trap maint_resume EXIT/{t=NR} END{exit !(p && s && t && p < s)}' "$ROOT/update.sh" && ok "pause and trap come before 'Switching to the new code'" || bad "update.sh does not pause before the swap"
(( fail )) && { echo "RESULT: FAILED"; exit 1; }; echo "RESULT: all passed"
