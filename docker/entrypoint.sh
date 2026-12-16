#!/bin/sh
# Runs Earshot as PUID:PGID (Unraid default 99:100 = nobody:users) so files in
# appdata are owned like every other container's.
set -e

PUID="${PUID:-99}"
PGID="${PGID:-100}"
DATA_DIR="${DATA_DIR:-/data}"

mkdir -p "$DATA_DIR"

if [ "$(id -u)" = "0" ]; then
  # Only touch files that aren't already owned correctly (fast on big folders).
  find "$DATA_DIR" \( ! -user "$PUID" -o ! -group "$PGID" \) -exec chown "$PUID:$PGID" {} + 2>/dev/null || true
  exec gosu "$PUID:$PGID" "$@"
fi

exec "$@"
