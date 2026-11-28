#!/usr/bin/env bash
# Orbitop uninstaller: puts back the wallpaper you had before, removes the wallpaper plugin, stops
# its telemetry server and removes the optional user service. Leaves this folder untouched.
set -euo pipefail

PORT="${ORBITOP_PORT:-47820}"
PLUGIN="orbitop"
UNIT="orbitop.service"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/orbitop"
QDBUS="$(command -v qdbus6 || command -v qdbus-qt6 || command -v qdbus || true)"

say() { printf '\033[1;36m>\033[0m %s\n' "$*"; }

saved="{}"
if [[ -s "$STATE_DIR/previous-wallpaper" ]]; then
  saved="$(python3 -c 'import json, sys; print(json.dumps(dict(l.strip().split("=", 1) for l in open(sys.argv[1]) if "=" in l)))' \
    "$STATE_DIR/previous-wallpaper")"
fi

if [[ -n $QDBUS ]] && "$QDBUS" org.kde.plasmashell /PlasmaShell >/dev/null 2>&1; then
  say "restoring the previous wallpaper"
  "$QDBUS" org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript "
var saved = $saved;
var ds = desktops(), n = 0;
for (var i = 0; i < ds.length; i++) {
  if (ds[i].wallpaperPlugin !== '$PLUGIN') continue;
  ds[i].wallpaperPlugin = saved[String(ds[i].id)] || 'org.kde.image';
  n++;
}
print('restored ' + n + ' screen(s)');"
  echo
fi

say "stopping the telemetry server"
if [[ -f "$UNIT_DIR/$UNIT" ]]; then
  systemctl --user disable --now "$UNIT" >/dev/null 2>&1 || true
  rm -f "$UNIT_DIR/$UNIT"
  systemctl --user daemon-reload
fi
pidfile="${XDG_RUNTIME_DIR:-/tmp}/orbitop-$PORT.pid"
if [[ -f $pidfile ]]; then
  pid="$(cat "$pidfile")"
  if [[ $pid =~ ^[0-9]+$ ]] && tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null | grep -q 'orbitop.py'; then
    kill "$pid" 2>/dev/null || true
  fi
fi

say "removing the wallpaper plugin"
kpackagetool6 --type Plasma/Wallpaper --remove "$PLUGIN" >/dev/null 2>&1 || true
rm -rf "$STATE_DIR"
say "done"
