#!/usr/bin/env bash
# Builds the Orbitop wallpaper package: the Plasma wallpaper with its telemetry server and the
# dashboard inside, so it is self-contained.
#
#   ./build.sh               dist/orbitop-<version>.tar.gz, ready for the KDE Store
#   ./build.sh --stage DIR   the package's files in DIR (used by install.sh and the AUR package)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VERSION="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["KPlugin"]["Version"])' "$ROOT/wallpaper/metadata.json")"
SERVER_VERSION="$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$ROOT/server/orbitop.py")"
if [[ $VERSION != "$SERVER_VERSION" ]]; then
  echo "version mismatch: wallpaper/metadata.json says $VERSION, server/orbitop.py says $SERVER_VERSION" >&2
  exit 1
fi

stage() {
  local dir=$1
  if [[ -e $dir ]] && [[ -n "$(ls -A "$dir")" ]]; then
    echo "refusing to stage into $dir: it is not empty" >&2
    exit 1
  fi
  mkdir -p "$dir/contents/server"
  cp "$ROOT/wallpaper/metadata.json" "$dir/"
  cp -r "$ROOT/wallpaper/contents/." "$dir/contents/"
  cp "$ROOT/server/orbitop.py" "$dir/contents/server/"
  cp -r "$ROOT/web" "$dir/contents/web"
  cp "$ROOT/LICENSE" "$dir/contents/LICENSE"
  find "$dir" \( -name '__pycache__' -o -name '*.pyc' \) -prune -exec rm -rf {} +
  chmod -R u=rwX,go=rX "$dir"
}

case "${1:-}" in
  --stage)
    [[ -n ${2:-} ]] || { echo "usage: $0 --stage DIR" >&2; exit 2; }
    stage "$2"
    ;;
  "")
    tmp="$(mktemp -d)"
    trap 'rm -rf "$tmp"' EXIT
    stage "$tmp/orbitop"
    mkdir -p "$ROOT/dist"
    out="$ROOT/dist/orbitop-$VERSION.tar.gz"
    # metadata.json at the top level, and no local user or group names inside the archive
    tar -C "$tmp/orbitop" --sort=name --owner=0 --group=0 --numeric-owner -czf "$out" metadata.json contents
    echo "$out"
    ;;
  -h | --help) sed -n '2,7p' "$0" ;;
  *) echo "unknown option: $1" >&2; exit 2 ;;
esac
