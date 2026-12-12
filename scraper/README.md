# Kindle highlights → vocab SRS pipeline

Every 4 hours, `scraper.py` on scraper-host drives the persistent Chrome
(muse-browser.service, CDP 127.0.0.1:9222, profile ~/.chrome-profile,
signed in to Amazon.co.jp) to https://read.amazon.co.jp/notebook,
enumerates annotated books, extracts highlights (text, location, color, note)
with infinite-scroll handling, enriches new words via the Jisho API
(reading + meaning, cached in jisho_cache.json, deconjugation fallback),
and POSTs them to the app-host vocab service ingest API
(http://localhost:3110/api/ingest, deck "Kindle Reading").
Idempotent: source_id = sha256(book|location|text)[:32], seen.json tracks
already-pushed highlights, ingest API also dedupes by (deck, source_id).

## Schedule
systemd timer `kindle-vocab-scraper.timer` on scraper-host, every 4 hours
(OnCalendar=*-*-* 00/4:35:00 UTC + up to 5min jitter, offset from the hourly
lyrics crawler at :20). The script also waits if the lyrics crawler lock is
held, since both share CDP 9222.

## Status / relogin detection
`~/kindle-vocab-scraper/status.json` written every run:
{last_run, result: ok|expired|error, new_words, total_highlights, books, detail}
Exit codes: 0 ok, 2 session expired, 1 error. On sign-in redirect the script
exits 2 and does NOT attempt login. The agent polls status.json via SSH
(`cat ~/kindle-vocab-scraper/status.json` on scraper-host) and pings the owner when
result=expired.

Relogin procedure: open https://browser.example.com/vnc.html,
sign in to Amazon.co.jp in the scraper-host browser (tick "Keep me signed in"),
then optionally run `python3 ~/kindle-vocab-scraper/scraper.py` to verify.

## Files
- scraper.py — pipeline (stdlib + vendored websocket-client from lyrics-crawler)
- status.json — last run status (see above)
- seen.json — source_ids already pushed
- jisho_cache.json — enrichment cache
- scraper.log — systemd service stdout is in journal; manual runs print to stdout

Japanese fonts (fonts-noto-cjk) installed on scraper-host Dec 11, 2026 so the
browser renders Japanese instead of tofu in screenshots/UI. Extraction is
DOM text and never depended on fonts.

## Re-login via 1Password service account (approval-gated)

When status.json shows result=expired, your agent pings the owner in chat.
ONLY after they approve there does Muse run `relogin.py`. It is NOT wired
into the 4-hour timer and must never run unattended: the approval in
chat is the gate. Exit codes: 0 notebook verified, 3 manual step needed
(captcha / email OTP / unexpected page; screenshot relogin-manual.png,
finish via https://browser.example.com/vnc.html), 4 not
configured, 1 error. Credential values are never logged.

One-time setup (owner, in their own 1Password admin session):
1. Create a dedicated vault named `Automation` and put a copy of the
   Amazon.co.jp login item in it, named exactly `Amazon.co.jp`
   (username + password; add the TOTP secret to the item if Amazon
   2FA uses an authenticator app, so `op --otp` can generate codes).
2. my.1password.com -> Developer -> Service Accounts -> create one
   (e.g. `scraper-host-relogin`), grant READ-ONLY access to the `Automation`
   vault only. Copy the token once at creation.
3. Put the token on scraper-host, root-only, NEVER in chat:
   `sudo sh -c 'printf "OP_SERVICE_ACCOUNT_TOKEN=%s\n" "TOKEN" > /root/.config/onepassword/service-account.env'`
   then `sudo chmod 600 /root/.config/onepassword/service-account.env`.
   (Or paste it into that file via an editor over SSH.)
4. Tell your agent it's done; first real run happens on next expiry + approval,
   or on request as a test while already signed in (script detects the
   live session and exits 0 without touching credentials... note: it
   fetches credentials first, so a test run also verifies SA access).

Config overrides via env: OP_ITEM (default "Amazon.co.jp"),
OP_VAULT (default "Automation"), OP_ENV_FILE, CDP_URL.
1Password CLI (op 2.43.0) installed Dec 11, 2026 from the official
apt repo (downloads.1password.com) with debsig policy.
