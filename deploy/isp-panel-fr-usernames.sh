#!/usr/bin/env bash
# Let customers whose username has no dot after the @ (rahim@sibpor) or more than one @ (rahim@sibpor@rightnet) log in.
# FreeRADIUS's stock policy.d/filter refuses both before it looks at the password. Only those two rules are commented
# out; the others (spaces, "..", a dot right after the @ or at the end) stay. Safe to run again.
#
#   sudo bash deploy/isp-panel-fr-usernames.sh             change, check the settings, restart FreeRADIUS (about a second;
#                                                          connected customers stay online). If the check or the restart
#                                                          fails, the old file is put back.
#   ... --no-restart                                       only change the file (install.sh checks and restarts itself)
#   ... --check                                            change nothing: exit 0 when both rules are already off
set -euo pipefail
MODE="${1:-}"
case "$MODE" in ""|--no-restart|--check) ;; *) echo "usage: $0 [--no-restart|--check]" >&2; exit 2 ;; esac

FR_DIR="${FR_DIR:-$(ls -d /etc/freeradius/*/ 2>/dev/null | head -n1 || true)}"; FR_DIR="${FR_DIR%/}"
F="$FR_DIR/policy.d/filter"
[[ -n "$FR_DIR" && -f "$F" ]] || { echo "FreeRADIUS policy file not found (run as root): $F" >&2; exit 1; }

LIVE='^[^#]*(Multiple @ in|Realm does not have at least one dot)'
if [[ "$MODE" == --check ]]; then
  ! grep -qE "$LIVE" "$F"
  exit
fi
[[ $EUID -eq 0 ]] || { echo "Run as root: sudo bash $0" >&2; exit 1; }

OLD="$(mktemp)"; trap 'rm -f "$OLD"' EXIT
cp "$F" "$OLD"
mkdir -p "$FR_DIR/isp-backups"               # FreeRADIUS never reads this folder
[[ -e "$FR_DIR/isp-backups/policy.d__filter.orig" ]] || cp -p "$F" "$FR_DIR/isp-backups/policy.d__filter.orig"

python3 - "$F" <<'PY'
import re, sys
p = sys.argv[1]
with open(p) as f: s = f.read()
for cond in (r"\(&User-Name =~ /@\[\^@\]\*@/[ \t]*\)",                                       # more than one @
             r"\(\(&User-Name =~ /@/\) && \(&User-Name !~ /@\(\.\+\)\\\.\(\.\+\)\$/\)\)"):      # no dot after the @
    rule = re.compile(r"^([ \t]*)if " + cond + r"[ \t]*\{\n(?:.*\n)*?\1\}[ \t]*\n", re.M)
    s = rule.sub(lambda m: "".join("#" + ln if ln.strip() else ln for ln in m.group(0).splitlines(True)), s)
with open(p, "w") as f: f.write(s)           # same file: its owner and permissions stay
PY

if grep -qE "$LIVE" "$F"; then
  cat "$OLD" > "$F"
  echo "The username rules in $F look different from the stock file, so nothing was changed." >&2
  exit 1
fi
[[ "$MODE" == --no-restart ]] && exit 0
if cmp -s "$OLD" "$F"; then
  echo "Already done: usernames with several @ are accepted. FreeRADIUS was not restarted."
  exit 0
fi

LOG="$(mktemp)"; trap 'rm -f "$OLD" "$LOG"' EXIT
if ! runuser -u freerad -- "$(command -v freeradius)" -Cx -lstdout -d "$FR_DIR" > "$LOG" 2>&1; then
  cat "$OLD" > "$F"
  tail -n 15 "$LOG" >&2
  echo "FreeRADIUS would not start with this change: the old file was put back. The running RADIUS was not touched." >&2
  exit 1
fi
if ! { systemctl restart freeradius && sleep 2 && systemctl is-active --quiet freeradius; }; then
  cat "$OLD" > "$F"
  systemctl restart freeradius || true
  echo "FreeRADIUS did not restart: the old file was put back. See: journalctl -u freeradius -n 30" >&2
  exit 1
fi
echo "Done: usernames with several @ can log in now. FreeRADIUS was restarted."
