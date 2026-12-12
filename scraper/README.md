# Kindle highlights → vocab SRS pipeline

`scraper.py` drives a persistent Chrome (via the DevTools protocol, signed in
to your Amazon account) to the Kindle notebook page
(`https://read.<AMAZON_DOMAIN>/notebook`), enumerates annotated books, extracts
highlights (text, location, color, note) with infinite-scroll handling,
enriches new words via the Jisho API (reading + meaning, cached in
`jisho_cache.json`, deconjugation fallback), and POSTs them to the vocab
service ingest API. Idempotent: source_id = sha256(book|location|text)[:32],
`seen.json` tracks already-pushed highlights, and the ingest API also dedupes
by (deck, source_id).

## Setup

Requirements: Python 3.10+, `websocket-client` (`pip install websocket-client`,
or vendor it and set `SCRAPER_VENDOR_DIR`), and a Chrome/Chromium with remote
debugging enabled that stays signed in to Amazon, e.g.:

```sh
google-chrome --remote-debugging-port=9222 --user-data-dir=$HOME/.chrome-profile
```

Sign in to Amazon in that Chrome once (tick "Keep me signed in"), then:

```sh
cp .env.example .env   # adjust VOCAB_API_URL, AMAZON_DOMAIN, token, ...
python3 scraper.py
```

## Configuration

Environment variables, or a `.env` file next to `scraper.py` (see `.env.example`;
real environment variables win). `.env` is gitignored.

| Variable | Default | Meaning |
|---|---|---|
| `VOCAB_API_URL` | `http://localhost:3110` | base URL of the vocab service |
| `VOCAB_INGEST_TOKEN` | *(unset)* | bearer token; must match the service's, if set there |
| `VOCAB_DECK` | `Kindle Reading` | deck to ingest into |
| `AMAZON_DOMAIN` | `amazon.co.jp` | Amazon marketplace for the notebook |
| `CHROME_CDP_URL` | `http://127.0.0.1:9222` | Chrome DevTools endpoint |
| `SCRAPER_SHARED_LOCK` | *(unset)* | lock file of another job sharing the Chrome; scraper waits while held |
| `SCRAPER_VENDOR_DIR` | *(unset)* | extra `sys.path` entry (vendored websocket-client) |
| `OP_VAULT` / `OP_ITEM` / `OP_ENV_FILE` | see `.env.example` | `relogin.py` only |

## Schedule

Run it on a timer (cron/systemd), e.g. every 4 hours:

```ini
# ~/.config/systemd/user/kindle-vocab-scraper.timer
[Timer]
OnCalendar=*-*-* 00/4:35:00
RandomizedDelaySec=5min
Persistent=true
[Install]
WantedBy=timers.target
```

## Status / relogin detection

`status.json` (next to `scraper.py`) is written every run:
`{last_run, result: ok|expired|error, new_words, total_highlights, books, detail}`.
Exit codes: 0 ok, 2 session expired, 1 error. On a sign-in redirect the script
exits 2 and does NOT attempt login — poll `status.json` (or the exit code) from
your monitoring and re-sign-in manually in the Chrome profile, then re-run.

## Files

- `scraper.py` — pipeline (stdlib + websocket-client)
- `relogin.py` — optional approval-gated re-login via 1Password (below)
- `status.json` — last run status
- `seen.json` — source_ids already pushed
- `jisho_cache.json` — enrichment cache

Tip: install CJK fonts (e.g. `fonts-noto-cjk`) on the scraper host so the
browser renders Japanese instead of tofu in screenshots/UI. Extraction is DOM
text and never depends on fonts.

## Re-login via 1Password service account (approval-gated, optional)

`relogin.py` can restore an expired Amazon session using credentials fetched
from 1Password via a service account. It is deliberately NOT wired into the
scraper timer: run it only after the owner explicitly approves, since it types
real credentials into the sign-in page. Exit codes: 0 notebook verified,
3 manual step needed (captcha / email OTP / unexpected page; screenshot saved
as `relogin-manual.png`), 4 not configured, 1 error. Credential values are
never logged or written to disk.

One-time setup (in your own 1Password admin session):

1. Create a dedicated vault (default name `Automation`) and put a copy of the
   Amazon login item in it (default item name `https://www.<AMAZON_DOMAIN>`;
   username + password; add the TOTP secret if Amazon 2FA uses an
   authenticator app, so `op --otp` can generate codes).
2. my.1password.com -> Developer -> Service Accounts -> create one, grant
   READ-ONLY access to that vault only. Copy the token once at creation.
3. Put the token in a root-only file on the scraper host, never in chat or git:
   `sudo sh -c 'printf "OP_SERVICE_ACCOUNT_TOKEN=%s\n" "TOKEN" > /root/.config/onepassword/service-account.env'`
   then `sudo chmod 600 /root/.config/onepassword/service-account.env`.
   (Path configurable via `OP_ENV_FILE`.)
4. Install the 1Password CLI (`op`) from 1password.com/downloads/command-line.

A test run while already signed in also verifies service-account access: it
fetches credentials first, then detects the live session and exits 0.
