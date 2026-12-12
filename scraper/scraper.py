#!/usr/bin/env python3
"""Kindle highlights -> vocab SRS pipeline.

Drives a persistent Chrome (DevTools protocol, signed in to your Amazon
account) to the Kindle notebook page, extracts highlights per annotated
book, enriches new words via Jisho, and POSTs them to the vocab ingest API.

Configuration is via environment / a .env file next to this script
(see .env.example): VOCAB_API_URL, VOCAB_INGEST_TOKEN, AMAZON_DOMAIN,
CHROME_CDP_URL, VOCAB_DECK.

Exit codes: 0 ok, 2 session expired (relogin needed), 1 other error.
Status JSON written next to this script every run:
{last_run, result: ok|expired|error, new_words, total_highlights, books, detail}
"""
import fcntl
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone

HOME = os.path.dirname(os.path.abspath(__file__))

def load_dotenv(path):
    """Minimal .env loader (KEY=value lines); real env vars win."""
    try:
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except FileNotFoundError:
        pass

load_dotenv(os.path.join(HOME, ".env"))
CDP_URL = os.environ.get("CHROME_CDP_URL") or os.environ.get("CDP_URL", "http://127.0.0.1:9222")
AMAZON_DOMAIN = os.environ.get("AMAZON_DOMAIN", "amazon.co.jp")
NOTEBOOK = f"https://read.{AMAZON_DOMAIN}/notebook"
API_URL = os.environ.get("VOCAB_API_URL", "http://localhost:3110").rstrip("/")
INGEST = os.environ.get("VOCAB_INGEST") or f"{API_URL}/api/ingest"
INGEST_TOKEN = os.environ.get("VOCAB_INGEST_TOKEN", "")
DECK = os.environ.get("VOCAB_DECK", "Kindle Reading")
STATUS = os.path.join(HOME, "status.json")
CACHE = os.path.join(HOME, "jisho_cache.json")
SEEN = os.path.join(HOME, "seen.json")
SHARED_LOCK = os.environ.get("SCRAPER_SHARED_LOCK", "")

if os.environ.get("SCRAPER_VENDOR_DIR"):
    sys.path.insert(0, os.environ["SCRAPER_VENDOR_DIR"])
sys.path.insert(0, os.path.join(HOME, "vendor"))


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def write_status(result, new_words=0, total=0, books=0, detail=""):
    data = {
        "last_run": datetime.now(timezone.utc).isoformat(),
        "result": result,
        "new_words": new_words,
        "total_highlights": total,
        "books": books,
        "detail": detail,
    }
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATUS)
    return data


class SessionExpired(Exception):
    pass


class CDP:
    def __init__(self):
        import websocket
        req = urllib.request.Request(f"{CDP_URL}/json/new?about:blank", method="PUT")
        self.tab = json.load(urllib.request.urlopen(req, timeout=10))
        self.ws = websocket.create_connection(self.tab["webSocketDebuggerUrl"], timeout=60)
        self.seq = 0
        self.call("Page.enable")
        self.call("Runtime.enable")

    def call(self, method, **params):
        self.seq += 1
        mid = self.seq
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        while True:
            m = json.loads(self.ws.recv())
            if m.get("id") == mid:
                if "error" in m:
                    raise RuntimeError(f"CDP {method}: {m['error']}")
                return m.get("result", {})

    def ev(self, expr):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True)
        if "exceptionDetails" in r:
            raise RuntimeError(f"JS error: {r['exceptionDetails']}")
        return r.get("result", {}).get("value")

    def navigate(self, url, wait=5):
        self.call("Page.navigate", url=url)
        time.sleep(wait)

    def close(self):
        try:
            self.ws.close()
            urllib.request.urlopen(f"{CDP_URL}/json/close/{self.tab['id']}", timeout=10)
        except Exception:
            pass


EXTRACT_BOOKS_JS = r"""
JSON.stringify([...document.querySelectorAll('.kp-notebook-library-each-book')].map(b => ({
  asin: b.id,
  title: (b.querySelector('h2') || {}).innerText || '',
  author: ((b.querySelector('p') || {}).innerText || '').replace(/^By:\s*/, '')
})))
"""

EXTRACT_ANN_JS = r"""
JSON.stringify([...document.querySelectorAll('#kp-notebook-annotations > div')].map(row => {
  const hl = row.querySelector('.kp-notebook-highlight');
  const note = row.querySelector('.kp-notebook-note');
  const header = row.querySelector('#annotationHighlightHeader');
  const loc = row.querySelector('#kp-annotation-location');
  const colorM = hl ? hl.className.match(/kp-notebook-highlight-(\w+)/) : null;
  return {
    id: row.id || '',
    text: hl ? (hl.querySelector('#highlight') || hl).innerText.trim() : '',
    color: colorM ? colorM[1] : '',
    header: header ? header.innerText.trim() : '',
    location: loc ? loc.value : '',
    note: (note && !note.classList.contains('aok-hidden')) ? note.innerText.trim() : ''
  };
}).filter(a => a.text))
"""

SCROLL_JS = r"""
(() => {
  let moved = false;
  document.querySelectorAll('.a-scroller, #kp-notebook-annotations').forEach(el => {
    const before = el.scrollTop;
    el.scrollTop = el.scrollHeight;
    if (el.scrollTop !== before) moved = true;
  });
  window.scrollTo(0, document.body.scrollHeight);
  return moved;
})()
"""


def wait_for(cdp, expr, timeout=20, interval=1.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cdp.ev(expr):
            return True
        time.sleep(interval)
    return False


def check_signed_in(cdp):
    url = cdp.ev("location.href") or ""
    if "/ap/signin" in url or "signin" in url.split("?")[0]:
        raise SessionExpired(f"redirected to sign-in: {url[:120]}")
    # notebook UI present?
    if not wait_for(cdp, "!!document.querySelector('.kp-notebook-library-each-book') || document.body.innerText.includes('Your Notes and Highlights')", timeout=15):
        url = cdp.ev("location.href") or ""
        if "/ap/signin" in url:
            raise SessionExpired(f"redirected to sign-in: {url[:120]}")
        raise RuntimeError(f"notebook UI not found at {url[:120]}")


def scrape(cdp):
    cdp.navigate(NOTEBOOK, wait=6)
    check_signed_in(cdp)
    # scroll library to load all books (infinite scroll)
    for _ in range(20):
        before = cdp.ev("document.querySelectorAll('.kp-notebook-library-each-book').length")
        cdp.ev(SCROLL_JS)
        time.sleep(2)
        after = cdp.ev("document.querySelectorAll('.kp-notebook-library-each-book').length")
        if after == before:
            break
    books = json.loads(cdp.ev(EXTRACT_BOOKS_JS))
    log(f"annotated books: {len(books)}")
    all_ann = []
    for book in books:
        cdp.ev(f"document.getElementById({json.dumps(book['asin'])}).querySelector('a').click()")
        wait_for(cdp, "document.querySelectorAll('#kp-notebook-annotations > div').length > 0", timeout=15)
        time.sleep(2)
        # scroll annotations to load all
        for _ in range(30):
            before = cdp.ev("document.querySelectorAll('#kp-notebook-annotations > div').length")
            cdp.ev(SCROLL_JS)
            time.sleep(2)
            after = cdp.ev("document.querySelectorAll('#kp-notebook-annotations > div').length")
            if after == before:
                break
        anns = json.loads(cdp.ev(EXTRACT_ANN_JS))
        log(f"{book['title']}: {len(anns)} highlights")
        for a in anns:
            a["book"] = book["title"]
            a["asin"] = book["asin"]
            all_ann.append(a)
    return books, all_ann



import re as _re
_JP_RE = _re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]")
# Surrounding punctuation stripped from short highlights. Note: ー (long
# vowel) and ・ inside a word are legitimate and never stripped internally.
_SURROUND_PUNCT = "。、，,・「」『』（）()【】［］[]〈〉《》!?！？:：;；…‥~〜\"\'“”‘’"
def normalize_word(text):
    """Normalize a highlighted word; return None for obvious junk.

    Kindle highlights often drag in trailing punctuation (主義。,
    当初、), stray spaces inside compounds (狂信 者), or Amazon error
    strings ("Sorry, we're unable to display this type of content.").
    Punctuation also broke enrichment: such cards landed with empty
    reading/meaning. Long highlights (>12 chars) are sentences/phrases
    and are kept intact.
    """
    t = (text or "").strip().strip("\u3000")
    if not t or not _JP_RE.search(t):
        return None  # empty, pure punctuation, or non-Japanese junk
    if len(t) > 12:
        return t
    t = _re.sub(r"[\s\u3000]+", "", t)  # spaces inside JP compounds are artifacts
    t = t.strip(_SURROUND_PUNCT)
    if not t or not _JP_RE.search(t):
        return None
    return t

# ---------- enrichment ----------
def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def jisho(word):
    url = "https://jisho.org/api/v1/search/words?keyword=" + urllib.parse.quote(word)
    req = urllib.request.Request(url, headers={"User-Agent": "kindle-vocab-scraper/1.0 (personal)"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r).get("data", [])


ENDINGS = ["ました", "ません", "ます", "ている", "ていた", "て", "た", "ない", "なかった",
           "れる", "られる", "せる", "させる", "たい", "そう", "です", "だ", "する", "した", "して"]


def enrich(word, cache):
    if word in cache:
        return cache[word]
    candidates = [word]
    if word.endswith("っ") and len(word) > 1:  # truncated highlight, e.g. 競っ -> 競う
        candidates += [word[:-1] + "う", word[:-1] + "る", word[:-1] + "つ"]
    for e in ENDINGS:
        if word.endswith(e) and len(word) > len(e):
            candidates.append(word[: -len(e)])
            candidates.append(word[: -len(e)] + "る")
    result = {"reading": "", "meaning": ""}
    for cand in candidates:
        try:
            data = jisho(cand)
        except Exception as ex:
            log(f"jisho error {cand}: {ex}")
            data = []
        time.sleep(0.6)  # polite
        # prefer exact slug/word match, then common
        pick = None
        for d in data:
            jp = d.get("japanese", [{}])[0]
            if jp.get("word") == cand or d.get("slug") == cand:
                pick = d
                break
        if pick is None and data and cand == word:
            pick = next((d for d in data if d.get("is_common")), data[0])
        if pick:
            jp = pick.get("japanese", [{}])[0]
            senses = pick.get("senses", [{}])[0]
            result = {
                "reading": jp.get("reading", ""),
                "meaning": "; ".join(senses.get("english_definitions", [])),
                # Canonical dictionary form when a truncated candidate matched exactly
                "word": jp.get("word") or cand,
            }
            break
    cache[word] = result
    return result


def main():
    # don't fight the lyrics crawler for CDP: wait briefly if it's mid-run
    lock = open(os.path.join(HOME, "scraper.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("another scraper run in progress, exiting")
        return 0
    if SHARED_LOCK and os.path.exists(SHARED_LOCK):
        for _ in range(12):
            lf = open(SHARED_LOCK, "w")
            try:
                fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lf, fcntl.LOCK_UN)
                lf.close()
                break
            except BlockingIOError:
                lf.close()
                log("shared Chrome busy (lock held), waiting 30s")
                time.sleep(30)

    cdp = CDP()
    try:
        books, anns = scrape(cdp)
    finally:
        cdp.close()

    seen = load_json(SEEN, {})
    cache = load_json(CACHE, {})
    items = []
    for a in anns:
        text = a["text"].strip()
        source_id = hashlib.sha256(
            f"{a['book']}|{a['location']}|{text}".encode()
        ).hexdigest()[:32]
        if source_id in seen:
            continue
        word = normalize_word(text)
        if word is None:  # Amazon error strings, pure punctuation, non-Japanese
            log(f"skipping junk highlight: {text[:60]!r}")
            seen[source_id] = {"word": text, "book": a["book"], "skipped": "junk",
                               "first_seen": datetime.now(timezone.utc).isoformat()}
            continue
        is_sentence = len(word) > 12
        enr = {"reading": "", "meaning": ""} if is_sentence else enrich(word, cache)
        if enr.get("word"):
            word = enr["word"]
        item = {
            "word": word,
            "reading": enr["reading"],
            "meaning": enr["meaning"],
            "sentence": word if is_sentence else "",
            "book": a["book"],
            "location": f"Location {a['location']}" if a["location"] else "",
            "source_id": source_id,
        }
        if a.get("note"):
            item["meaning"] = (item["meaning"] + f" [note: {a['note']}]").strip()
        items.append(item)
        seen[source_id] = {"word": text, "book": a["book"], "first_seen": datetime.now(timezone.utc).isoformat()}

    new_words = 0
    if items:
        body = json.dumps({"deck": DECK, "items": items}).encode()
        headers = {"Content-Type": "application/json"}
        if INGEST_TOKEN:
            headers["Authorization"] = f"Bearer {INGEST_TOKEN}"
        req = urllib.request.Request(INGEST, data=body, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as r:
            resp = json.load(r)
        log(f"ingest response: {resp}")
        new_words = resp.get("added", len(items)) if isinstance(resp, dict) else len(items)
    with open(SEEN, "w") as f:
        json.dump(seen, f, ensure_ascii=False, indent=2)
    with open(CACHE, "w") as f:
        json.dump(cache, f, ensure_ascii=False, indent=2)
    write_status("ok", new_words=new_words, total=len(anns), books=len(books))
    log(f"done: {len(anns)} highlights, {new_words} new")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SessionExpired as e:
        log(f"SESSION EXPIRED: {e}")
        write_status("expired", detail=str(e))
        sys.exit(2)
    except Exception as e:
        log(f"ERROR: {e}")
        write_status("error", detail=str(e))
        sys.exit(1)
