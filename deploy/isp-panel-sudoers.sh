#!/usr/bin/env bash
# Write /etc/sudoers.d/isp-panel: the only root (and freerad) commands the panel may run. Used by install.sh and
# update.sh, so a new rule reaches a running server with a normal update. The file is checked with visudo before
# it replaces the old one; a bad file never lands.
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "run as root" >&2; exit 1; }

TARGET=/etc/sudoers.d/isp-panel
TMP="$(mktemp /etc/sudoers.d/.isp-panel.XXXXXX)"
trap 'rm -f "$TMP"' EXIT

# the panel restarts FreeRADIUS after router changes (nothing else)
echo "isp-panel ALL=(root) NOPASSWD: /usr/bin/systemctl reload freeradius, /usr/bin/systemctl restart freeradius, /usr/bin/systemctl start --no-block isp-panel-fwsync.service" > "$TMP"

# ...and first runs FreeRADIUS's own config check as the service user, so a restart that would fail (wrong database
# password, broken file) never stops the server that is running. Same search order as radius.FR_BIN_DIRS.
FR_BIN=""
for d in /usr/sbin /usr/bin /sbin /bin; do
  [[ -x "$d/freeradius" ]] && { FR_BIN="$d/freeradius"; break; }
done
if [[ -n "$FR_BIN" ]] && id freerad >/dev/null 2>&1; then
  echo "isp-panel ALL=(freerad) NOPASSWD: $FR_BIN -Cx -lstdout" >> "$TMP"
fi

chmod 440 "$TMP"
visudo -cf "$TMP" >/dev/null
mv -f "$TMP" "$TARGET"
trap - EXIT
