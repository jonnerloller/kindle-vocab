#!/usr/bin/env python3
import hashlib, hmac, json, os, sqlite3, time, csv, io, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

# 12-factor config: everything deployment-specific comes from the
# environment (see .env.example). Defaults make a fresh clone just work.
DB = os.environ.get("VOCAB_DB_PATH") or os.environ.get("DB_PATH", "./data/vocab.db")
HOST = os.environ.get("VOCAB_HOST", "0.0.0.0")
PORT = int(os.environ.get("VOCAB_PORT") or os.environ.get("PORT", "3110"))
# Optional: when set, POST /api/ingest requires "Authorization: Bearer <token>".
# Unset = open (fine for localhost-only deployments).
INGEST_TOKEN = os.environ.get("VOCAB_INGEST_TOKEN", "")
DATA_DIR = os.path.join(os.path.dirname(__file__), "data")

# stage -> (name, interval seconds to next review after passing into it)
STAGES = [
    ("New", 0), ("Apprentice 1", 4*3600), ("Apprentice 2", 8*3600),
    ("Apprentice 3", 86400), ("Apprentice 4", 2*86400),
    ("Guru 1", 7*86400), ("Guru 2", 14*86400),
    ("Master", 30*86400), ("Enlightened", 120*86400), ("Burned", None),
]
BURNED = len(STAGES) - 1

def db():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    return c

def init():
    d = os.path.dirname(os.path.abspath(DB)); os.makedirs(d, exist_ok=True)
    c = db()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS decks(id INTEGER PRIMARY KEY, name TEXT UNIQUE, kind TEXT);
    CREATE TABLE IF NOT EXISTS cards(
      id INTEGER PRIMARY KEY, deck_id INTEGER REFERENCES decks(id),
      word TEXT, reading TEXT DEFAULT '', meaning TEXT DEFAULT '',
      sentence TEXT DEFAULT '', book TEXT DEFAULT '', location TEXT DEFAULT '',
      source_id TEXT, needs_enrichment INTEGER DEFAULT 0,
      stage INTEGER DEFAULT 0, due_at REAL DEFAULT 0,
      correct INTEGER DEFAULT 0, incorrect INTEGER DEFAULT 0,
      last_reviewed REAL, burned INTEGER DEFAULT 0,
      created_at REAL, UNIQUE(deck_id, source_id));
    CREATE INDEX IF NOT EXISTS idx_cards_deck_due ON cards(deck_id, due_at);
    """)
    decks = [("Kindle Reading","kindle"), ("LINE Manga","manual")] + [(f"JLPT {l}","jlpt") for l in ["N5","N4","N3","N2","N1"]]
    for name, kind in decks:
        c.execute("INSERT OR IGNORE INTO decks(name,kind) VALUES(?,?)", (name, kind))
    c.commit()
    # seed JLPT if empty
    for level in ["N5","N4","N3","N2","N1"]:
        did = c.execute("SELECT id FROM decks WHERE name=?", (f"JLPT {level}",)).fetchone()[0]
        n = c.execute("SELECT COUNT(*) FROM cards WHERE deck_id=?", (did,)).fetchone()[0]
        path = os.path.join(DATA_DIR, level.lower() + ".json")
        if n == 0 and os.path.exists(path):
            words = json.load(open(path))
            now = time.time()
            c.executemany(
                "INSERT OR IGNORE INTO cards(deck_id,word,reading,meaning,sentence,source_id,created_at) VALUES(?,?,?,?,?,?,?)",
                [(did, w["word"], w.get("reading",""), "; ".join(w.get("meanings",[])),
                  (w.get("examples") or [{}])[0].get("ja",""), "openjlpt:"+w["id"], now) for w in words])
            c.commit()
    c.close()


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

def _kana_variants(s):
    """Hiragana/katakana spellings of the same reading."""
    hira = "".join(chr(ord(ch) - 0x60) if "ァ" <= ch <= "ヶ" else ch for ch in s)
    kata = "".join(chr(ord(ch) + 0x60) if "ぁ" <= ch <= "ゖ" else ch for ch in s)
    return {s, hira, kata}

def sentence_display(word, reading, sentence):
    """Example sentence with the target in its full (kanji) form.

    Some source examples write the target word in kana, which gives away
    the reading the learner is supposed to recall. Replace the kana form
    (including conjugated stems, e.g. おどろいた for 驚く/おどろく) with
    the full form. Display-only: the stored sentence is untouched.
    """
    s = sentence or ""
    if not s or not word or not reading or word == reading or word in s:
        return s
    # Kanji stem already present (conjugated full form, e.g. 入って for
    # 入る): the kana reading elsewhere is another word (auxiliary いる).
    i = 0
    while i < min(len(word), len(reading)) and word[-1 - i] == reading[-1 - i]:
        i += 1
    if i and word[:-i] and word[:-i] in s:
        return s
    for form in _kana_variants(reading):
        if form in s:
            return s.replace(form, word)
    # Conjugated form: word and reading share a kana suffix (okurigana);
    # swap the reading stem for the kanji stem, keeping the conjugation.
    i = 0
    while i < min(len(word), len(reading)) and word[-1 - i] == reading[-1 - i]:
        i += 1
    if i:
        stem_word, stem_reading = word[:-i], reading[:-i]
        if len(stem_reading) >= 2 and stem_word not in s:
            for form in _kana_variants(stem_reading):
                if form in s:
                    return s.replace(form, stem_word)
    return s


# ---------- manual-add enrichment (Jisho, same approach as scraper) ----------
_ENDINGS = ["ました","ません","ます","ている","ていた","て","た","ない","なかった",
            "れる","られる","せる","させる","たい","そう","です","だ","する","した","して"]
def enrich(word):
    """Best-effort reading/meaning from Jisho; empty strings on any failure."""
    candidates = [word]
    if word.endswith("っ") and len(word) > 1:
        candidates += [word[:-1] + "う", word[:-1] + "る", word[:-1] + "つ"]
    for e in _ENDINGS:
        if word.endswith(e) and len(word) > len(e):
            candidates += [word[:-len(e)], word[:-len(e)] + "る"]
    for cand in candidates:
        try:
            url = "https://jisho.org/api/v1/search/words?keyword=" + urllib.parse.quote(cand)
            req = urllib.request.Request(url, headers={"User-Agent": "kindle-vocab/1.0 (personal)"})
            with urllib.request.urlopen(req, timeout=8) as r:
                data = json.load(r).get("data", [])
        except Exception:
            return {"reading": "", "meaning": ""}
        pick = None
        for d in data:
            jp = d.get("japanese", [{}])[0]
            if jp.get("word") == cand or d.get("slug") == cand:
                pick = d; break
        if pick is None and data and cand == word:
            pick = next((d for d in data if d.get("is_common")), data[0])
        if pick:
            jp = pick.get("japanese", [{}])[0]
            senses = pick.get("senses", [{}])[0]
            return {"reading": jp.get("reading", ""),
                    "meaning": "; ".join(senses.get("english_definitions", []))}
    return {"reading": "", "meaning": ""}

def card_dict(r):
    d = dict(r); d["stage_name"] = STAGES[d["stage"]][0]
    d["sentence_display"] = sentence_display(d.get("word", ""), d.get("reading", ""), d.get("sentence", ""))
    return d

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code); self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def body_json(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length",0))) or b"{}")

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query); c = db(); now = time.time()
        try:
            if u.path == "/health":
                return self.send_json({"ok": True})
            STATIC = {
                "/": ("index.html", "text/html; charset=utf-8"),
                "/manifest.json": ("static/manifest.json", "application/manifest+json"),
                "/sw.js": ("static/sw.js", "text/javascript; charset=utf-8"),
                "/icon-192.png": ("static/icon-192.png", "image/png"),
                "/icon-512.png": ("static/icon-512.png", "image/png"),
                "/icon-maskable-512.png": ("static/icon-maskable-512.png", "image/png"),
                "/apple-touch-icon.png": ("static/apple-touch-icon.png", "image/png"),
            }
            if u.path in STATIC:
                fname, ctype = STATIC[u.path]
                body = open(os.path.join(os.path.dirname(__file__), fname), "rb").read()
                self.send_response(200); self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-cache")
                if u.path == "/sw.js":
                    self.send_header("Service-Worker-Allowed", "/")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body); return
            if u.path == "/api/decks":
                rows = c.execute("""SELECT d.*, COUNT(cards.id) total,
                  COALESCE(SUM(CASE WHEN cards.burned=0 AND cards.stage>0 AND cards.due_at<=? THEN 1 ELSE 0 END),0) due,
                  COALESCE(SUM(CASE WHEN cards.stage=0 AND cards.burned=0 THEN 1 ELSE 0 END),0) new_count,
                  COALESCE(SUM(cards.burned),0) burned_count,
                  MIN(CASE WHEN cards.burned=0 AND cards.stage>0 AND cards.due_at>? THEN cards.due_at END) next_due_at
                  FROM decks d LEFT JOIN cards ON cards.deck_id=d.id GROUP BY d.id ORDER BY d.id""",(now,now)).fetchall()
                decks = []
                for r in rows:
                    d = dict(r)
                    # Cards a review session can serve right now: due reviews
                    # plus unseen new cards. "due" alone reads as broken
                    # (0) while new cards are still reviewable.
                    d["available_count"] = d["due"] + d["new_count"]
                    decks.append(d)
                return self.send_json(decks)
            if u.path == "/api/stats":
                rows = c.execute("SELECT stage, COUNT(*) n FROM cards GROUP BY stage").fetchall()
                due = c.execute("SELECT COUNT(*) FROM cards WHERE burned=0 AND stage>0 AND due_at<=?",(now,)).fetchone()[0]
                new = c.execute("SELECT COUNT(*) FROM cards WHERE burned=0 AND stage=0").fetchone()[0]
                return self.send_json({"stages":{STAGES[r[0]][0]:r[1] for r in rows},
                    "total": c.execute("SELECT COUNT(*) FROM cards").fetchone()[0],
                    "due": due, "new": new, "available": due + new,
                    "next_due_at": c.execute("SELECT MIN(due_at) FROM cards WHERE burned=0 AND stage>0 AND due_at>?",(now,)).fetchone()[0]})
            if u.path == "/api/review":
                # mode=review -> due cards only; mode=new -> new cards only
                # (separate Review / New buttons, Dec 13 2026). No mode
                # returns both for backward compatibility.
                deck = q.get("deck",[""])[0]; limit = int(q.get("limit",["50"])[0])
                new_limit = int(q.get("new",["10"])[0])
                mode = q.get("mode",[""])[0]
                did = self.deck_id(c, deck)
                due = [] if mode == "new" else c.execute("SELECT * FROM cards WHERE deck_id=? AND burned=0 AND stage>0 AND due_at<=? ORDER BY RANDOM() LIMIT ?",(did,now,limit)).fetchall()
                new = [] if mode == "review" else c.execute("SELECT * FROM cards WHERE deck_id=? AND burned=0 AND stage=0 ORDER BY RANDOM() LIMIT ?",(did,new_limit)).fetchall()
                return self.send_json({"due":[card_dict(r) for r in due],"new":[card_dict(r) for r in new]})
            if u.path == "/api/words":
                deck = q.get("deck",[""])[0]; since = float(q.get("since",["0"])[0])
                search = q.get("q",[""])[0]; stage = q.get("stage",[""])[0]
                limit = min(int(q.get("limit",["200"])[0]), 1000); offset = int(q.get("offset",["0"])[0])
                sql = "SELECT cards.*, decks.name deck FROM cards JOIN decks ON decks.id=cards.deck_id WHERE cards.created_at>=?"
                args=[since]
                if deck: sql+=" AND decks.name=?"; args.append(deck)
                if search: sql+=" AND (word LIKE ? OR reading LIKE ? OR meaning LIKE ?)"; args += [f"%{search}%"]*3
                if stage!="": sql+=" AND stage=?"; args.append(int(stage))
                sql += " ORDER BY cards.id LIMIT ? OFFSET ?"; args += [limit, offset]
                return self.send_json([card_dict(r) for r in c.execute(sql,args).fetchall()])
            if u.path == "/api/export.csv":
                deck = q.get("deck",[""])[0]
                sql="SELECT word,reading,meaning,sentence,book FROM cards JOIN decks ON decks.id=cards.deck_id"
                args=[]
                if deck: sql+=" WHERE decks.name=?"; args.append(deck)
                out=io.StringIO(); w=csv.writer(out, delimiter="\t"); w.writerow(["word","reading","meaning","sentence","book"])
                for r in c.execute(sql,args): w.writerow(list(r))
                body=out.getvalue().encode()
                self.send_response(200); self.send_header("Content-Type","text/tab-separated-values; charset=utf-8")
                self.send_header("Content-Disposition","attachment; filename=vocab.tsv")
                self.send_header("Content-Length",str(len(body))); self.end_headers(); self.wfile.write(body); return
            return self.send_json({"error":"not found"},404)
        finally: c.close()

    def deck_id(self, c, name):
        r = c.execute("SELECT id FROM decks WHERE name=?",(name,)).fetchone()
        if not r:
            c.execute("INSERT INTO decks(name,kind) VALUES(?,'custom')",(name,)); c.commit()
            r = c.execute("SELECT id FROM decks WHERE name=?",(name,)).fetchone()
        return r[0]

    def do_POST(self):
        u = urlparse(self.path); c = db(); now = time.time()
        try:
            if u.path == "/api/ingest" and INGEST_TOKEN:
                auth = self.headers.get("Authorization", "")
                if not hmac.compare_digest(auth, f"Bearer {INGEST_TOKEN}"):
                    return self.send_json({"error": "unauthorized"}, 401)
            data = self.body_json()
            if u.path == "/api/ingest":
                did = self.deck_id(c, data.get("deck","Kindle Reading"))
                added=skipped=rejected=0
                for it in data.get("items",[]):
                    word = normalize_word(it.get("word",""))
                    if word is None:
                        rejected += 1; continue
                    sentence = it.get("sentence","")
                    if sentence and normalize_word(sentence) == word and len(sentence.strip()) <= 12:
                        sentence = ""  # was only flagged a sentence due to punctuation
                    # One card per word per deck: re-highlights / punctuation
                    # variants of an existing word are duplicates.
                    if c.execute("SELECT 1 FROM cards WHERE deck_id=? AND word=?", (did, word)).fetchone():
                        skipped += 1; continue
                    sid = it.get("source_id") or hashlib.sha256(
                        f"{did}|{word}|{sentence}".encode()).hexdigest()
                    cur = c.execute("""INSERT OR IGNORE INTO cards
                      (deck_id,word,reading,meaning,sentence,book,location,source_id,needs_enrichment,created_at)
                      VALUES(?,?,?,?,?,?,?,?,?,?)""",
                      (did,word,it.get("reading",""),it.get("meaning",""),
                       sentence,it.get("book",""),it.get("location",""),sid,
                       0 if (it.get("reading") and it.get("meaning")) else 1, now))
                    added += cur.rowcount; skipped += 1-cur.rowcount
                c.commit(); return self.send_json({"added":added,"skipped":skipped,"rejected":rejected})
            if u.path == "/api/add":
                # Manual add (e.g. words met while reading manga). Dedupes
                # per deck on the normalized word: re-adding returns the
                # existing card untouched, never a second card.
                deck_name = (data.get("deck") or "LINE Manga").strip() or "LINE Manga"
                word = normalize_word(data.get("word", ""))
                if word is None:
                    return self.send_json({"status": "rejected",
                        "error": "Not a Japanese word (empty, punctuation, or no Japanese characters)."}, 400)
                did = self.deck_id(c, deck_name)
                existing = c.execute("SELECT * FROM cards WHERE deck_id=? AND word=?", (did, word)).fetchone()
                if existing:
                    return self.send_json({"status": "duplicate", "deck": deck_name,
                                           "card": card_dict(existing)})
                reading = (data.get("reading") or "").strip()
                meaning = (data.get("meaning") or "").strip()
                if not (reading and meaning):
                    enr = enrich(word)
                    reading = reading or enr["reading"]
                    meaning = meaning or enr["meaning"]
                sid = "manual:" + hashlib.sha256(f"{did}|{word}".encode()).hexdigest()
                cur = c.execute("""INSERT OR IGNORE INTO cards
                  (deck_id,word,reading,meaning,sentence,book,source_id,needs_enrichment,created_at)
                  VALUES(?,?,?,?,?,?,?,?,?)""",
                  (did, word, reading, meaning, (data.get("sentence") or "").strip(),
                   deck_name if deck_name == "LINE Manga" else "", sid,
                   0 if (reading and meaning) else 1, now))
                c.commit()
                card = c.execute("SELECT * FROM cards WHERE deck_id=? AND word=?", (did, word)).fetchone()
                if cur.rowcount == 0:
                    return self.send_json({"status": "duplicate", "deck": deck_name, "card": card_dict(card)})
                return self.send_json({"status": "added", "deck": deck_name, "card": card_dict(card)}, 201)
            if u.path == "/api/review/grade":
                r = c.execute("SELECT * FROM cards WHERE id=?",(data["id"],)).fetchone()
                if not r: return self.send_json({"error":"no card"},404)
                stage = r["stage"]
                if data.get("correct"):
                    # advance=False: correct after a wrong answer in the same
                    # session — card is done for the period at its dropped
                    # stage, scheduled from there, no stage gain.
                    if data.get("advance") is False:
                        stage = max(1, stage)
                    else:
                        stage = min(stage+1, BURNED)
                    c.execute("UPDATE cards SET stage=?,due_at=?,correct=correct+1,last_reviewed=?,burned=? WHERE id=?",
                        (stage, now+(STAGES[stage][1] or 0), now, 1 if stage==BURNED else 0, data["id"]))
                else:
                    # Wrong is NOT done for the period: drop stage once
                    # (WaniKani-style, 2 from Guru+; penalize=False on
                    # repeat wrongs in the same session) and stay due
                    # (due_at=now) until answered correctly.
                    if data.get("penalize") is not False:
                        penalty = 2 if stage>=5 else 1
                        stage = max(1, stage-penalty) if stage>0 else 1
                        c.execute("UPDATE cards SET stage=?,due_at=?,incorrect=incorrect+1,last_reviewed=?,burned=0 WHERE id=?",
                            (stage, now, now, data["id"]))
                    else:
                        c.execute("UPDATE cards SET due_at=?,last_reviewed=?,burned=0 WHERE id=?",
                            (now, now, data["id"]))
                c.commit()
                return self.send_json(card_dict(c.execute("SELECT * FROM cards WHERE id=?",(data["id"],)).fetchone()))
            if u.path in ("/api/burn","/api/unburn","/api/delete"):
                if u.path=="/api/burn":
                    c.execute("UPDATE cards SET burned=1,stage=? WHERE id=?",(BURNED,data["id"]))
                elif u.path=="/api/unburn":
                    c.execute("UPDATE cards SET burned=0,stage=1,due_at=? WHERE id=?",(now+STAGES[1][1],data["id"]))
                else:
                    c.execute("DELETE FROM cards WHERE id=?",(data["id"],))
                c.commit(); return self.send_json({"ok":True})
            return self.send_json({"error":"not found"},404)
        finally: c.close()

if __name__ == "__main__":
    init()
    print(f"kindle-vocab on {HOST}:{PORT} db={DB} ingest_auth={bool(INGEST_TOKEN)}", flush=True)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()
