#!/usr/bin/env python3
"""Amazon re-login via 1Password service account — APPROVAL-GATED.

ONLY run this after the owner explicitly approves. It is deliberately
NOT wired into the scraper timer. Flow on expiry: scraper status.json
result=expired -> owner is notified -> owner approves -> run this
script -> notebook session restored.

Credential handling: token read from root-only env file via sudo, passed
only in the `op` subprocess environment. Username/password/OTP are held
in memory, typed into the page via CDP Input.insertText, and NEVER
logged, printed, or written to disk.

Exit codes: 0 ok (notebook verified), 3 manual step needed (captcha /
email OTP / unexpected page; screenshot saved), 4 not configured
(blank/missing token or item), 1 other error.
"""
import base64
import json
import os
import subprocess
import sys
import time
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
ENV_FILE = os.environ.get("OP_ENV_FILE", "/root/.config/onepassword/service-account.env")
OP_ITEM = os.environ.get("OP_ITEM", f"https://www.{AMAZON_DOMAIN}")
OP_VAULT = os.environ.get("OP_VAULT", "Automation")
STATUS = os.path.join(HOME, "status.json")
SHOT = os.path.join(HOME, "relogin-manual.png")
if os.environ.get("SCRAPER_VENDOR_DIR"):
    sys.path.insert(0, os.environ["SCRAPER_VENDOR_DIR"])
sys.path.insert(0, os.path.join(HOME, "vendor"))


def log(msg):
    print(f"[{datetime.now(timezone.utc).isoformat()}] {msg}", flush=True)


def read_token():
    try:
        out = subprocess.run(["sudo", "-n", "cat", ENV_FILE],
                             capture_output=True, text=True, timeout=15)
    except Exception:
        return ""
    if out.returncode != 0:
        return ""
    for line in out.stdout.splitlines():
        line = line.strip()
        if line.startswith("OP_SERVICE_ACCOUNT_TOKEN="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def op_get(token, *args):
    env = dict(os.environ, OP_SERVICE_ACCOUNT_TOKEN=token)
    r = subprocess.run(["op", *args], capture_output=True, text=True,
                       timeout=60, env=env)
    return r


def fetch_credentials(token):
    r = op_get(token, "item", "get", OP_ITEM, "--vault", OP_VAULT,
               "--format", "json")
    if r.returncode != 0:
        # op stderr may name the item/vault, never credential values
        log(f"op item get failed: {r.stderr.strip()[:300]}")
        return None
    item = json.loads(r.stdout)
    user = pw = ""
    for f in item.get("fields", []):
        purpose = (f.get("purpose") or "").upper()
        fid = (f.get("id") or "").lower()
        if purpose == "USERNAME" or fid == "username":
            user = f.get("value") or ""
        elif purpose == "PASSWORD" or fid == "password":
            pw = f.get("value") or ""
    otp = ""
    r = op_get(token, "item", "get", OP_ITEM, "--vault", OP_VAULT, "--otp")
    if r.returncode == 0:
        otp = r.stdout.strip()
    if not user or not pw:
        log("item found but username/password field missing")
        return None
    return user, pw, otp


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
            raise RuntimeError("JS error")
        return r.get("result", {}).get("value")

    def navigate(self, url, wait=6):
        self.call("Page.navigate", url=url)
        time.sleep(wait)

    def screenshot(self):
        r = self.call("Page.captureScreenshot", format="png")
        with open(SHOT, "wb") as f:
            f.write(base64.b64decode(r["data"]))
        log(f"screenshot saved: {SHOT}")

    def fill(self, selector, value):
        ok = self.ev(
            f"(()=>{{const el=document.querySelector({json.dumps(selector)});"
            f"if(!el) return false; el.focus(); el.value=''; return true;}})()")
        if not ok:
            return False
        self.call("Input.insertText", text=value)
        time.sleep(0.5)
        return True

    def click(self, selector):
        return bool(self.ev(
            f"(()=>{{const el=document.querySelector({json.dumps(selector)});"
            f"if(!el) return false; el.click(); return true;}})()"))

    def close(self):
        try:
            self.ws.close()
            urllib.request.urlopen(f"{CDP_URL}/json/close/{self.tab['id']}", timeout=10)
        except Exception:
            pass


PAGE_STATE_JS = r"""
JSON.stringify({
  url: location.href,
  hasEmail: !!document.querySelector('#ap_email, input[name=email], input[type=email]'),
  hasPassword: !!document.querySelector('#ap_password, input[name=password], input[type=password]'),
  hasOtp: !!document.querySelector('#auth-mfa-otpcode, input[name=otpCode], #cvf-input-code'),
  hasCaptcha: !!document.querySelector('#auth-captcha-image, img[src*=captcha], input[name*=captcha i]'),
  notebook: !!document.querySelector('.kp-notebook-library-each-book, #kp-notebook-annotations'),
  text: (document.body ? document.body.innerText.slice(0, 600) : '')
})
"""


def page_state(cdp):
    return json.loads(cdp.ev(PAGE_STATE_JS))


def manual(cdp, why):
    log(f"manual step needed: {why}")
    try:
        cdp.screenshot()
    except Exception:
        pass
    return 3


def main():
    token = read_token()
    if not token:
        log(f"not configured: OP_SERVICE_ACCOUNT_TOKEN blank/missing in {ENV_FILE}")
        log("create the service account, put token in that file "
            "(root-only), never in chat. See README.")
        return 4
    creds = fetch_credentials(token)
    if not creds:
        log(f"not configured: could not read item '{OP_ITEM}' in vault '{OP_VAULT}'")
        return 4
    user, pw, otp = creds
    log(f"credentials fetched from 1Password item '{OP_ITEM}' (values not logged)")

    cdp = CDP()
    try:
        cdp.navigate(NOTEBOOK)
        st = page_state(cdp)
        if st["notebook"]:
            log("already signed in; notebook loads")
            return finish_ok()
        if st["hasCaptcha"]:
            return manual(cdp, "captcha on sign-in page")
        if st["hasEmail"]:
            if not cdp.fill("#ap_email, input[name=email], input[type=email]", user):
                return manual(cdp, "email field not fillable")
            cdp.click("#continue, input[type=submit], button[type=submit]")
            time.sleep(5)
            st = page_state(cdp)
        if st["hasCaptcha"]:
            return manual(cdp, "captcha after email step")
        if not st["hasPassword"]:
            return manual(cdp, f"unexpected page after email step: {st['url']}")
        # keep-me-signed-in if offered
        cdp.ev("(()=>{const c=document.querySelector('#rememberMe, input[name=rememberMe]');"
               "if(c && !c.checked) c.click(); return !!c;})()")
        if not cdp.fill("#ap_password, input[name=password], input[type=password]", pw):
            return manual(cdp, "password field not fillable")
        cdp.click("#signInSubmit, input[type=submit], button[type=submit]")
        time.sleep(7)
        st = page_state(cdp)
        if st["hasOtp"]:
            if otp:
                if not cdp.fill("#auth-mfa-otpcode, input[name=otpCode], #cvf-input-code", otp):
                    return manual(cdp, "OTP field not fillable")
                cdp.click("#auth-signin-button, input[type=submit], button[type=submit]")
                time.sleep(7)
                st = page_state(cdp)
            else:
                return manual(cdp, "OTP requested but item has no TOTP")
        if st["hasCaptcha"]:
            return manual(cdp, "captcha after password step")
        if not st["notebook"]:
            cdp.navigate(NOTEBOOK)
            st = page_state(cdp)
        if st["notebook"]:
            log("sign-in succeeded; notebook verified")
            return finish_ok()
        return manual(cdp, f"sign-in did not reach notebook: {st['url']}")
    finally:
        cdp.close()


def finish_ok():
    data = {
        "last_run": datetime.now(timezone.utc).isoformat(),
        "result": "ok",
        "new_words": 0,
        "total_highlights": 0,
        "books": 0,
        "detail": "relogin verified notebook; next scraper run refreshes counts",
    }
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATUS)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log(f"error: {type(e).__name__}: {e}")
        sys.exit(1)
