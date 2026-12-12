#!/usr/bin/env bash
# Consistent online backup of kindle-vocab SQLite DB.
# Local rotation (14) + copy to NAS (/mnt/nas/backups/kindle-vocab, 14).
set -euo pipefail
CONTAINER="${KV_CONTAINER:-kindle-vocab}"
LOCAL_DIR="${KV_BACKUP_DIR:-$HOME/backups/kindle-vocab}"
NAS_DIR="${KV_NAS_DIR:-/mnt/nas/backups/kindle-vocab}"
RETENTION="${KV_BACKUP_RETENTION:-14}"
STAMP="$(date +%Y%m%d_%H%M%S)"
NAME="kindle-vocab-${STAMP}.db.gz"
mkdir -p "$LOCAL_DIR"
docker inspect -f '{{.State.Running}}' "$CONTAINER" | grep -q true
# Online backup via SQLite backup API inside container (WAL-safe)
docker exec "$CONTAINER" python3 -c "
import sqlite3
src=sqlite3.connect('file:/data/vocab.db?mode=ro',uri=True)
dst=sqlite3.connect('/data/.backup-tmp.db')
src.backup(dst); dst.close(); src.close()
"
TMP="$(mktemp -d "$LOCAL_DIR/.stage.XXXXXX")"; trap 'rm -rf "$TMP"; docker exec "$CONTAINER" rm -f /data/.backup-tmp.db >/dev/null 2>&1 || true' EXIT
docker cp "$CONTAINER:/data/.backup-tmp.db" "$TMP/vocab.db"
# Verify integrity before keeping it
python3 - "$TMP/vocab.db" <<'PY'
import sqlite3,sys
c=sqlite3.connect(f"file:{sys.argv[1]}?mode=ro",uri=True)
r=c.execute("PRAGMA integrity_check").fetchone()[0]
n=c.execute("SELECT COUNT(*) FROM cards").fetchone()[0]
print(f"integrity_check={r} cards={n}")
sys.exit(0 if r=="ok" else 1)
PY
gzip -c "$TMP/vocab.db" > "$LOCAL_DIR/$NAME"
chmod 600 "$LOCAL_DIR/$NAME" 2>/dev/null || true
# Copy to NAS (writable as root via systemd timer; sudo fallback for manual runs)
if mkdir -p "$NAS_DIR" 2>/dev/null && cp "$LOCAL_DIR/$NAME" "$NAS_DIR/$NAME" 2>/dev/null; then
  echo "nas: $NAS_DIR/$NAME"
elif sudo -n mkdir -p "$NAS_DIR" 2>/dev/null && sudo -n cp "$LOCAL_DIR/$NAME" "$NAS_DIR/$NAME" 2>/dev/null; then
  echo "nas (sudo): $NAS_DIR/$NAME"
else
  echo "WARNING: NAS copy failed (mount down or no permission); local backup kept" >&2
fi
# Rotation: keep newest $RETENTION in each location
for d in "$LOCAL_DIR" "$NAS_DIR"; do
  ls -1t "$d"/kindle-vocab-*.db.gz 2>/dev/null | tail -n +"$((RETENTION+1))" | while read -r f; do rm -f "$f" 2>/dev/null || sudo -n rm -f "$f" || true; done
done
echo "backup ok: $LOCAL_DIR/$NAME ($(du -h "$LOCAL_DIR/$NAME" | awk '{print $1}')); local kept=$(ls -1 "$LOCAL_DIR"/kindle-vocab-*.db.gz | wc -l), retention=$RETENTION"
