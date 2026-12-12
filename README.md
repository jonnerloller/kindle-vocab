# kindle-vocab

Japanese vocabulary SRS (WaniKani-style stage ladder) fed by Kindle highlights + JLPT decks.
Single Python-stdlib container, SQLite in docker volume `kindle_vocab_data` (/data/vocab.db).

## Run
`docker compose up -d --build` — web UI + API on host port 3110 (http://localhost:3110/).
LAN only until Cloudflare Tunnel route added: suggested `vocab.example.com -> http://localhost:3110/`,
behind your access control of choice.

## SRS stages
New -> Apprentice 1 (4h) -> Apprentice 2 (8h) -> Apprentice 3 (1d) -> Apprentice 4 (2d)
-> Guru 1 (1w) -> Guru 2 (2w) -> Master (1mo) -> Enlightened (4mo) -> Burned.
Wrong answer drops 1 stage (2 from Guru+), min Apprentice 1. Manual burn/unburn in UI and API.

## Decks
"Kindle Reading" (rolling, fed by ingest API), JLPT N5/N4/N3/N2/N1 seeded on first boot.
JLPT data: OpenJLPT (github.com/evanclan/OpenJLPT), CC BY-SA 4.0, levels follow Jonathan Waller's
community lists (JLPT has published no official lists since 2010); meanings/examples via JMdict/Tatoeba.
Bundled in data/n{5..1}.json.

## API
- GET /health
- GET /api/decks — decks with due/new/total/burned counts
- GET /api/review?deck=JLPT%20N5&limit=50&new=10 — due + new cards
- POST /api/review/grade {id, correct}
- POST /api/burn | /api/unburn | /api/delete {id}
- POST /api/ingest {deck, items:[{word,reading?,meaning?,sentence?,book?,location?,source_id}]}
  Idempotent by (deck, source_id); source_id defaults to hash(deck,word,sentence).
  Missing reading/meaning -> needs_enrichment=1.
- GET /api/words?deck=&q=&stage=&since=&limit=&offset=
- GET /api/stats
- GET /api/export.csv?deck= — TSV (Anki-importable). No .apkg in v1.

## Backup
Automated daily 04:10 America/Los_Angeles via systemd timer `kindle-vocab-backup.timer`
(system unit; service runs `backup.sh` in this repo as root so it can write the NAS CIFS mount).
`backup.sh` takes a consistent online snapshot via the SQLite backup API inside the container
(WAL-safe), verifies `integrity_check`, gzips to `~/backups/kindle-vocab/kindle-vocab-YYYYMMDD_HHMMSS.db.gz`
(keep 14) and copies to NAS `/mnt/nas/backups/kindle-vocab/` (keep 14).
Manual run: `./backup.sh` (sudo fallback for the NAS copy). Logs: `journalctl -u kindle-vocab-backup.service`.
Restore: gunzip a backup, stop container, replace /data/vocab.db in volume
`kindle-vocab_kindle_vocab_data`, start container.

## Deployment
Live on app-host (`~/repo/kindle-vocab/`, docker compose, port 3110), exposed at
https://vocab.example.com via Cloudflare Tunnel + Access. Installable PWA.
Scraper (`scraper/`) runs on scraper-host against the signed-in Amazon.co.jp notebook session,
ingesting highlights via the API; `scraper/relogin.py` is approval-gated (1Password
service account, token root-only on scraper-host, never in this repo).
