"""Pages that go wrong, in the real Chrome. Local server, one tab, opened and closed here.

python3 bench_refresh.py --browser Default"""

import http.server
import json
import subprocess
import sys
import threading
import time
import use_live as live

SESSION = "use-live-refresh"
S = dict(mode="same", text="Waiting for parcel", hits=0)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        S["hits"] += 1
        mode, code = S["mode"], 200
        if self.path == "/api":
            time.sleep(3 if mode == "slow" else 0)
            body = S["text"]
        elif mode == "error":
            code, body = 503, "<h1>Service unavailable</h1><p>Try again later</p>"
        elif mode == "login" and self.path != "/login" and self.path != "/api":
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
            return
        elif self.path == "/login":
            body = "<h1>Sign in</h1><input type=password>"
        else:
            body = (
                "<h1>Order</h1><p>Help Cart Account</p><p id=s>Loading</p><script>"
                "fetch('/api').then(r=>r.text()).then(t=>{s.textContent=t})</script>"
            )
        self.send_response(code)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(body.encode())


def chrome(*args):
    return subprocess.run(
        ["chrome-use", *sys.argv[1:], "--session", SESSION, *args],
        capture_output=True, text=True, timeout=60,
    )


def trial(name, mode, text, seconds):
    """Watch with a 12 s refresh (the public minimum is 60 s) and switch after the baseline."""
    from live_page import Page

    S.update(mode="same", text="Waiting for parcel")
    for _ in range(3):
        opened = chrome("open", f"{BASE}?case={mode}-{len(text)}")
        if opened.returncode == 0:
            break
    else:
        raise SystemExit("could not open the test page: " + opened.stdout[-300:])
    time.sleep(2)
    cli = ["chrome-use", *sys.argv[1:], "--session", SESSION, "--json"]
    page = Page(cli, lambda: live.command(cli + ["snapshot", "-i", "-c"]),
                until_gone="Waiting for parcel", reload_every=12)
    stop = threading.Event()
    first = page.baseline(stop)
    S.update(mode=mode, text=text)
    if mode == "down":
        SERVER.shutdown()
        SERVER.server_close()
    start = time.monotonic()
    try:
        _, state = page.follow(seconds * 1000, stop, first)
    except Exception as err:
        state = type(err).__name__
    print(json.dumps(dict(case=name, result=state, seconds=round(time.monotonic() - start, 1))), flush=True)


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = "http://127.0.0.1:%d/order" % SERVER.server_port

if __name__ == "__main__":
    threading.Thread(target=SERVER.serve_forever, daemon=True).start()
    try:
        trial("same text, normal reloads", "same", "Waiting for parcel", 45)
        trial("same text, slow data after reload", "slow", "Waiting for parcel", 45)
        trial("status changed, only a reload shows it", "same", "Delivered", 60)
        trial("server answers 503", "error", "", 100)
        trial("redirected to login", "login", "", 60)
        trial("server is gone", "down", "", 120)
    finally:
        chrome("done")
