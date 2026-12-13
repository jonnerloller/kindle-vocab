# kindle-vocab

Japanese vocabulary SRS (WaniKani-style stage ladder) fed by Kindle highlights + JLPT decks.
Single Python-stdlib container, SQLite database in a docker volume. Installable PWA.
All deployment-specific values come from environment variables — the code in this
repo runs as-is anywhere; you inject your own config via `.env`.

## Quickstart

```sh
git clone https://github.com/jonnerloller/kindle-vocab.git
cd kindle-vocab
docker compose up -d --build
open http://localhost:3110/
```

That's it: JLPT N5–N1 decks seed on first boot, the "Kindle Reading" deck starts
empty and fills via the ingest API (see `scraper/` for the Kindle highlights pipeline).
PWA icons are generated during the docker build (`tools/generate_icons.py`), so
no binary assets are stored in git; running without docker, generate them once
with `pip install pillow && python3 tools/generate_icons.py` (needs a CJK font,
e.g. `fonts-noto-cjk`).

## Configuration

Copy `.env.example` to `.env` and adjust; every value has a working default.
`.env` is gitignored — never commit real values.

| Variable | Default | Meaning |
|---|---|---|
| `VOCAB_HOST` | `0.0.0.0` | bind address inside the container |
| `VOCAB_PORT` | `3110` | host + container port |
| `VOCAB_DB_PATH` | `/data/vocab.db` | DB path inside the container (`/data` is the `kindle_vocab_data` volume) |
| `VOCAB_INGEST_TOKEN` | *(unset)* | if set, `POST /api/ingest` requires `Authorization: Bearer <token>` |
| `VOCAB_CONTAINER` | `kindle-vocab` | container name (used by `backup.sh`) |
| `VOCAB_BACKUP_DIR` | `./backups` | local backup directory |
| `VOCAB_BACKUP_REMOTE_DIR` | *(unset)* | optional second backup destination (NAS, synced folder) |
| `VOCAB_BACKUP_RETENTION` | `14` | backups kept per location |

Running without docker also works: `VOCAB_DB_PATH=./data/vocab.db python3 app.py`
(stdlib only, Python 3.10+).

## Deploying publicly

The app itself has no login — put it behind something that does. Typical setup:
a reverse proxy terminating TLS + an auth layer (Cloudflare Access, Authelia,
oauth2-proxy, Tailscale, basic auth, ...), with the container bound to localhost/LAN only.

Example Caddyfile (swap in your own hostname):

```
vocab.example.com {
    reverse_proxy localhost:3110
}
```

And set `VOCAB_INGEST_TOKEN` (e.g. `openssl rand -hex 32`) so the ingest endpoint
isn't open to anyone who can reach the service; give the same value to the scraper.
Note the review/grade endpoints are unauthenticated by design — the proxy/auth
layer in front is what protects them.

## SRS stages

New -> Apprentice 1 (4h) -> Apprentice 2 (8h) -> Apprentice 3 (1d) -> Apprentice 4 (2d)
-> Guru 1 (1w) -> Guru 2 (2w) -> Master (1mo) -> Enlightened (4mo) -> Burned.
Wrong answer drops 1 stage (2 from Guru+), min Apprentice 1, once per session, and the card stays due — it re-queues within the session and is only done for the period once answered correctly (then scheduled at the dropped stage, no gain). Manual burn/unburn in UI and API.
Each deck has separate Review (due only) and New (unseen only, 10/session) buttons; queues are shuffled and never mixed.

## Decks

"Kindle Reading" (rolling, fed by ingest API), "LINE Manga" (manual adds via the "+ Add word" form / `POST /api/add`), JLPT N5/N4/N3/N2/N1 seeded on first boot.
JLPT data: OpenJLPT (github.com/evanclan/OpenJLPT), CC BY-SA 4.0, levels follow Jonathan Waller's
community lists (JLPT has published no official lists since 2010); meanings/examples via JMdict/Tatoeba.
Bundled in `data/n{5..1}.json`.

## API

- GET /health
- GET /api/decks — decks with due/new/total/burned counts
- GET /api/review?deck=JLPT%20N5&mode=review|new&limit=50&new=10 — due-only or new-only cards (random order; no mode = both)
- POST /api/add {word, deck?="LINE Manga", reading?, meaning?, sentence?} — manual add; normalizes the word, dedupes per deck (re-adding returns {status:"duplicate", card} and changes nothing), auto-fills reading/meaning via Jisho when omitted (saved with needs_enrichment=1 if no match), 400 {status:"rejected"} for non-Japanese junk
- POST /api/review/grade {id, correct, penalize?, advance?} — wrong stays due; advance=false schedules at current stage
- POST /api/burn | /api/unburn | /api/delete {id}
- POST /api/ingest {deck, items:[{word,reading?,meaning?,sentence?,book?,location?,source_id}]}
  Idempotent by (deck, source_id); source_id defaults to hash(deck,word,sentence).
  Missing reading/meaning -> needs_enrichment=1. Bearer-token auth if
  `VOCAB_INGEST_TOKEN` is set.
- GET /api/words?deck=&q=&stage=&since=&limit=&offset=
- GET /api/stats
- GET /api/export.csv?deck= — TSV (Anki-importable). No .apkg in v1.

## Scraper

`scraper/` contains the Kindle highlights pipeline: it drives a Chrome signed in
to your Amazon account (via DevTools protocol), extracts notebook highlights,
enriches them via Jisho, and POSTs to `/api/ingest`. Configure via `scraper/.env`
(see `scraper/.env.example` and `scraper/README.md`). It can run on a different
machine than the service — point `VOCAB_API_URL` at wherever the service lives.

## Backup

`./backup.sh` takes a consistent online snapshot via the SQLite backup API inside
the container (WAL-safe), verifies `integrity_check`, gzips it to
`$VOCAB_BACKUP_DIR/kindle-vocab-YYYYMMDD_HHMMSS.db.gz`, optionally copies to
`$VOCAB_BACKUP_REMOTE_DIR`, and rotates to `$VOCAB_BACKUP_RETENTION` per location.
Schedule it with cron or a systemd timer, e.g. daily:

```ini
# ~/.config/systemd/user/kindle-vocab-backup.timer
[Timer]
OnCalendar=*-*-* 04:10:00
Persistent=true
[Install]
WantedBy=timers.target
```

Restore: gunzip a backup, stop the container, replace the DB file in the
`kindle_vocab_data` volume (default `/data/vocab.db`), start the container.
