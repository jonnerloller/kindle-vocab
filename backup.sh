#!/usr/bin/env bash
# Consistent online backup of the kindle-vocab SQLite DB.
# Config via environment or a .env file next to this script (see .env.example):
#   VOCAB_CONTAINER        container name          (default: kindle-vocab)
#   VOCAB_DB_PATH          DB path in container    (default: /data/vocab.db)
#   VOCAB_BACKUP_DIR       local backup directory  (default: ./backups)
#   VOCAB_BACKUP_REMOTE_DIR optional second copy destination (NAS, synced
#                          folder, ...); empty = local rotation only
#   VOCAB_BACKUP_RETENTION how many to keep        (default: 14)
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
# shellcheck disable=SC1091
[ -f "$SCRIPT_DIR/.env" ] && set -a && . "$SCRIPT_DIR/.env" && set +a
CONTAINER="${VOCAB_CONTAINER:-kindle-vocab}"
DB_PATH="${VOCAB_DB_PATH:-/data/vocab.db}"
LOCAL_DIR="${VOCAB_BACKUP_DIR:-$SCRIPT_DIR/backups}"
REMOTE_DIR="${VOCAB_BACKUP_REMOTE_DIR:-}"
RETENTION="${VOCAB_BACKUP_RETENTION:-14}"
STAMP="$(date +%Y%m%d_%H%M%S)"
NAME="kindle-vocab-${STAMP}.db.gz"
mkdir -p "$LOCAL_DIR"
docker inspect -f '{{.State.Running}}' "$CONTAINER" | grep -q true
# Online backup via SQLite backup API inside container (WAL-safe)
docker exec -e VOCAB_DB_PATH="$DB_PATH" "$CONTAINER" python3 -c "
import os, sqlite3
db = os.environ['VOCAB_DB_PATH']
src = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
dst = sqlite3.connect(os.path.join(os.path.dirname(db), '.backup-tmp.db'))
src.backup(dst); dst.close(); src.close()
"
TMP="$(mktemp -d "$LOCAL_DIR/.stage.XXXXXX")"
trap 'rm -rf "$TMP"; docker exec "$CONTAINER" rm -f "$(dirname "$DB_PATH")/.backup-tmp.db" >/dev/null 2>&1 || true' EXIT
docker cp "$CONTAINER:$(dirname "$DB_PATH")/.backup-tmp.db" "$TMP/vocab.db"
# Verify integrity before keeping it
python3 - "$TMP/vocab.db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
r = c.execute("PRAGMA integrity_check").fetchone()[0]
n = c.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
print(f"integrity_check={r} cards={n}")
sys.exit(0 if r == "ok" else 1)
PY
gzip -c "$TMP/vocab.db" > "$LOCAL_DIR/$NAME"
chmod 600 "$LOCAL_DIR/$NAME" 2>/dev/null || true
# Optional second copy (sudo fallback for mounts writable only as root)
if [ -n "$REMOTE_DIR" ]; then
  if mkdir -p "$REMOTE_DIR" 2>/dev/null && cp "$LOCAL_DIR/$NAME" "$REMOTE_DIR/$NAME" 2>/dev/null; then
    echo "remote: $REMOTE_DIR/$NAME"
  elif sudo -n mkdir -p "$REMOTE_DIR" 2>/dev/null && sudo -n cp "$LOCAL_DIR/$NAME" "$REMOTE_DIR/$NAME" 2>/dev/null; then
    echo "remote (sudo): $REMOTE_DIR/$NAME"
  else
    echo "WARNING: remote copy failed (mount down or no permission); local backup kept" >&2
  fi
fi
# Rotation: keep newest $RETENTION in each location
for d in "$LOCAL_DIR" "$REMOTE_DIR"; do
  [ -n "$d" ] && [ -d "$d" ] || continue
  ls -1t "$d"/kindle-vocab-*.db.gz 2>/dev/null | tail -n +"$((RETENTION+1))" | while read -r f; do rm -f "$f" 2>/dev/null || sudo -n rm -f "$f" || true; done
done
echo "backup ok: $LOCAL_DIR/$NAME ($(du -h "$LOCAL_DIR/$NAME" | awk '{print $1}')); local kept=$(ls -1 "$LOCAL_DIR"/kindle-vocab-*.db.gz | wc -l), retention=$RETENTION"
