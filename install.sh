#!/usr/bin/env bash
# Orbitop installer, for running from a source checkout.
#   1. installs the Orbitop Plasma 6 wallpaper (it carries its own telemetry server)
#   2. sets it as the wallpaper of your top-most screen
#
#   --screen N   use Plasma screen N instead of the top-most one
#   --no-apply   only install; pick "Orbitop" yourself in Configure Desktop and Wallpaper
#   --service    also run the server as a systemd user service, so the dashboard is always
#                available at http://127.0.0.1:47820/ in a browser
#
# Re-run it to update. ./uninstall.sh puts your previous wallpaper back.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${ORBITOP_PORT:-47820}"
PLUGIN="orbitop"
UNIT="orbitop.service"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/orbitop"
INSTALLED="${XDG_DATA_HOME:-$HOME/.local/share}/plasma/wallpapers/$PLUGIN"
QDBUS="$(command -v qdbus6 || command -v qdbus-qt6 || command -v qdbus || true)"

APPLY=1
SERVICE=0
SCREEN=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --no-apply) APPLY=0 ;;
    --service) SERVICE=1 ;;
    --screen) SCREEN="${2:?--screen needs a number}"; shift ;;
    -h | --help) sed -n '2,12p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
[[ -z $SCREEN || $SCREEN =~ ^[0-9]+$ ]] || { echo "--screen takes a screen number" >&2; exit 2; }

say() { printf '\033[1;36m>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!\033[0m %s\n' "$*" >&2; }

# --- requirements
command -v python3 >/dev/null || { echo "Python 3 is required (python3)." >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' || { echo "Python 3.9 or newer is required." >&2; exit 1; }
command -v kpackagetool6 >/dev/null || { echo "kpackagetool6 not found: Orbitop needs KDE Plasma 6." >&2; exit 1; }
qml_has() {
  local d
  for d in /usr/lib/qt6/qml /usr/lib64/qt6/qml /usr/lib/*-linux-gnu/qt6/qml /usr/lib/qt/qml /usr/local/lib/qt6/qml; do
    [[ -e $d/$1 ]] && return 0
  done
  return 1
}
qml_has QtWebEngine/qmldir || warn "Qt WebEngine for QML doesn't seem to be installed; the wallpaper will tell you which package to add (Arch: qt6-webengine, Debian/Ubuntu: qml6-module-qtwebengine, Fedora: qt6-qtwebengine)."
qml_has org/kde/plasma/plasma5support/qmldir || warn "plasma5support doesn't seem to be installed; the wallpaper needs it to start its server."

# --- the wallpaper package
say "installing the Orbitop wallpaper"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
"$ROOT/build.sh" --stage "$tmp/$PLUGIN"
if kpackagetool6 --type Plasma/Wallpaper --show "$PLUGIN" >/dev/null 2>&1; then
  kpackagetool6 --type Plasma/Wallpaper --upgrade "$tmp/$PLUGIN" >/dev/null
else
  kpackagetool6 --type Plasma/Wallpaper --install "$tmp/$PLUGIN" >/dev/null
fi
mkdir -p "$STATE_DIR"

# --- optional always-on service
if [[ $SERVICE == 1 ]]; then
  say "user service $UNIT on 127.0.0.1:$PORT"
  mkdir -p "$UNIT_DIR"
  cat >"$UNIT_DIR/$UNIT" <<EOF
[Unit]
Description=Orbitop telemetry server (dashboard at http://127.0.0.1:$PORT/)
After=graphical-session.target
PartOf=graphical-session.target

[Service]
ExecStart=/usr/bin/env python3 "$INSTALLED/contents/server/orbitop.py" --port $PORT
Restart=on-failure
RestartSec=3
Nice=10

[Install]
WantedBy=graphical-session.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable "$UNIT" >/dev/null 2>&1
  systemctl --user restart "$UNIT"
fi

# --- set it as a wallpaper
if [[ $APPLY == 1 ]]; then
  if [[ -z $QDBUS ]] || ! "$QDBUS" org.kde.plasmashell /PlasmaShell >/dev/null 2>&1; then
    say "Plasma isn't reachable over D-Bus; pick 'Orbitop' in Configure Desktop and Wallpaper"
  else
    say "setting it as the wallpaper of ${SCREEN:+screen }${SCREEN:-your top-most screen}"
    # Desktop scripting: pick the screen, leave room for its panels, and remember the previous
    # wallpaper plugin so uninstall.sh can put it back.
    script=$(cat <<JS
var PLUGIN = "$PLUGIN", WANT = "$SCREEN";
var ds = desktops(), target = null;
for (var i = 0; i < ds.length; i++) {
  var g = screenGeometry(ds[i].screen);
  if (WANT !== "") { if (ds[i].screen === Number(WANT)) target = { screen: ds[i].screen }; continue; }
  if (target === null || g.y < target.y || (g.y === target.y && g.x < target.x)) target = { screen: ds[i].screen, x: g.x, y: g.y };
}
if (target === null) {
  print("error=no such screen");
} else {
  var bottom = 0, top = 0, ps = panels();
  for (var j = 0; j < ps.length; j++) {
    if (ps[j].screen !== target.screen) continue;
    if (ps[j].location === "bottom") bottom = Math.max(bottom, ps[j].height + 16);
    if (ps[j].location === "top") top = Math.max(top, ps[j].height + 16);
  }
  var prev = [];
  for (var k = 0; k < ds.length; k++) {
    var d = ds[k];
    if (d.screen !== target.screen) continue;
    if (d.wallpaperPlugin !== PLUGIN) prev.push(d.id + "=" + d.wallpaperPlugin);
    d.currentConfigGroup = ["Wallpaper", PLUGIN, "General"];
    d.writeConfig("Url", "http://127.0.0.1:$PORT/");
    d.writeConfig("TopInset", top);
    d.writeConfig("BottomInset", bottom);
    d.wallpaperPlugin = PLUGIN;
    d.reloadConfig();
  }
  print("screen " + target.screen + "; margins " + top + "/" + bottom + "; previous=" + prev.join(","));
}
JS
)
    out="$("$QDBUS" org.kde.plasmashell /PlasmaShell org.kde.PlasmaShell.evaluateScript "$script")"
    echo "  $out"
    [[ $out == error=* ]] && exit 1
    prev="${out##*previous=}"
    if [[ -n $prev && $prev != "$out" ]]; then
      # keep the earliest record per desktop, so re-running doesn't forget the original wallpaper
      touch "$STATE_DIR/previous-wallpaper"
      IFS=, read -ra pairs <<<"$prev"
      for pair in "${pairs[@]}"; do
        grep -q "^${pair%%=*}=" "$STATE_DIR/previous-wallpaper" || echo "$pair" >>"$STATE_DIR/previous-wallpaper"
      done
    fi
  fi
fi

say "done: the dashboard is at http://127.0.0.1:$PORT/ whenever the wallpaper (or the service) is running"
