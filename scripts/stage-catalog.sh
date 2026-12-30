#!/usr/bin/env bash
# Stage the amctl catalog (installed by `am ai sync` / `npx @asrax/setup sync`) into ./catalog
# so the Docker build bakes it into /opt/asrax. CI builds skip this and get an empty catalog.
set -euo pipefail
SRC="${ASRAX_HOME:-$HOME/.asrax}"
DST="$(cd "$(dirname "$0")/.." && pwd)/catalog"
[ -d "$SRC/skills" ] || [ -d "$SRC/profiles" ] || { echo "no catalog in $SRC" >&2; exit 1; }
find "$DST" -mindepth 1 ! -name .gitkeep -delete
for d in skills profiles agents rules commands agent-bindings; do
  [ -d "$SRC/$d" ] || continue
  mkdir -p "$DST/$d"
  tar -C "$SRC/$d" --exclude=.git --exclude=node_modules --exclude=__pycache__ -cf - . | tar -C "$DST/$d" -xf -
done
echo "staged: skills=$(ls "$DST/skills" 2>/dev/null | wc -l) profiles=$(ls "$DST/profiles" 2>/dev/null | wc -l) from $SRC"
