"""The watch against the loop an agent would write by hand. Real Chrome, local page.

python3 bench_compare.py {watch|loop|careful} [rounds] --browser Default

watch    live_page.Page
loop     read the page text every INTERVAL s, report as soon as the old text is missing
careful  the same loop, but reads again 2 s later before reporting
Loops that need a refresh reload the page every REFRESH s, the same as the watch."""

import http.server
import json
import random
import subprocess
import sys
import threading
import time
import use_live as live
from live_page import Page

METHOD, ROUNDS = sys.argv[1], int(sys.argv[2])
CLI = ["chrome-use", *sys.argv[3:], "--session", "use-live-compare-" + METHOD, "--json"]
OLD, INTERVAL, REFRESH = "Waiting for parcel", 5, 12
S = dict(mode="same", text=OLD)
LOCK = threading.Lock()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        path, code, mode = self.path.split("?")[0], 200, S["mode"]
        if path == "/api":
            time.sleep(3 if mode == "slow" else 0)
            body = S["text"]
        elif path == "/login":
            body = "<h1>Sign in</h1><input type=password>"
        elif mode == "error":
            code, body = 503, "<h1>Service unavailable</h1><p>Try again later</p>"
        elif mode == "login":
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
            return
        else:
            again = "setInterval(f,300)" if "live" in self.path else ""
            body = (
                "<h1>Order</h1><p>Help Cart Account</p><p id=s>Loading</p><script>"
                "f=()=>fetch('/api').then(r=>r.text()).then(t=>{if(s.textContent!=t)s.textContent=t});"
                "f();%s</script>" % again
            )
        self.send_response(code)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())


def chrome(*args):
    with LOCK:
        done = subprocess.run([*CLI, *args], capture_output=True, text=True, timeout=60)
    try:
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {}


def gone():
    """True, False, or None when the page could not be read."""
    reply = chrome("eval", "document.body.innerText.includes(%s)" % json.dumps(OLD))
    if not reply.get("success"):
        return None
    value = json.dumps(reply.get("data"))
    return False if "true" in value else True if "false" in value else None


def loop(refresh, seconds, careful, begin):
    loaded = time.monotonic()
    while time.monotonic() - begin < seconds:
        time.sleep(INTERVAL)
        if refresh and time.monotonic() - loaded >= REFRESH:
            chrome("eval", "location.reload()")
            loaded = time.monotonic()
            time.sleep(1)
        if gone():
            if careful:
                time.sleep(2)
                if not gone():
                    continue
            return "matched"
    return "quiet"


def trial(name, refresh, mode, text, seconds, expect):
    S.update(mode="same", text=OLD)
    for _ in range(3):
        if chrome("open", "%s?%s-%d" % (BASE, "again" if refresh else "live", time.time())).get("success"):
            break
    time.sleep(2)
    if gone() is not False:
        raise SystemExit("the test page did not load")
    stop = threading.Event()
    changed = [None]

    def change():
        S.update(mode=mode, text=text)
        changed[0] = time.monotonic()

    begin = time.monotonic()
    # A random moment, so no method is lucky with its own rhythm.
    timer = threading.Timer(random.uniform(4, 12), change)
    if METHOD == "watch":
        page = Page(CLI, lambda: live.command(CLI + ["snapshot", "-i", "-c"]),
                    until_gone=OLD, reload_every=REFRESH if refresh else None)
        first = page.baseline(stop)
        begin = time.monotonic()
        timer.start()
        try:
            _, state = page.follow(seconds * 1000, stop, first)
        except Exception as err:
            state = "%s: %s" % (type(err).__name__, str(err)[:80])
    else:
        timer.start()
        state = loop(refresh, seconds, METHOD == "careful", begin)
    end = time.monotonic()
    timer.cancel()
    woke = state == "matched"
    row = dict(method=METHOD, case=name, result=state, right=woke == expect)
    if woke and changed[0]:
        row["delay_s"] = round(end - changed[0], 1)
    print(json.dumps(row), flush=True)


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = "http://127.0.0.1:%d/order" % SERVER.server_port

if __name__ == "__main__":
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    try:
        for _ in range(ROUNDS):
            trial("page updates itself", False, "same", "Paid", 30, True)
            trial("only a reload shows it", True, "same", "Delivered", 45, True)
            trial("nothing changed, slow data", True, "slow", OLD, 45, False)
            trial("server answers 503", True, "error", "", 45, False)
            trial("redirected to login", True, "login", "", 45, False)
    finally:
        chrome("done")
