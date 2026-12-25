"""Watch a real local page in Chrome. Needs chrome-use; opens and closes one tab.

python3 bench_page.py [rounds] [chrome-use global options, e.g. --browser Default]
"""

import http.server
import json
import statistics
import subprocess
import sys
import threading
import time
from live_stream import Stream
from live_wake import Waker

SESSION = "use-live-bench"
STATE = dict(value="Waiting for payment", goto="")
HTML = """<!doctype html><title>bench</title><h1>Order</h1><p id=status></p><p id=clock></p><button>Help</button>
<script>const q=new URLSearchParams(location.search);
const tick=async()=>{const r=await (await fetch("/state")).json();
if(r.goto&&location.pathname!==r.goto){location.href=r.goto;return}
if(document.getElementById("status").textContent!==r.value)document.getElementById("status").textContent=r.value};
tick();setInterval(tick,50);
if(q.has("clock"))setInterval(()=>{document.getElementById("clock").textContent="Ends in "+Date.now()},1000)</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = (json.dumps(STATE) if self.path == "/state" else HTML).encode()
        self.send_response(200)
        kind = "application/json" if self.path == "/state" else "text/html"
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def chrome(*args):
    return subprocess.run(
        ["chrome-use", "--session", SESSION, *args],
        capture_output=True,
        text=True,
        timeout=60,
    )


def scenario(base, name, rounds, wait, change, query="", **condition):
    """Wake latency, false wakes and the time until the tab can be used after a stop."""
    row = dict(scenario=name, wake_ms=[], missed=0, early_wakes=0, usable_ms=[], results=[])
    job = dict(kind="chrome", target=SESSION, samples=600, wait_change_ms=10000, **condition)
    for i in range(rounds):
        STATE.update(value="Waiting for payment", goto="")
        chrome("open", base + query)
        wakes, done, cv = [], [], threading.Condition()

        def sink(e):
            with cv:
                wakes.append(time.monotonic())
                cv.notify_all()

        def output(e):
            if e["event"] == "done":
                with cv:
                    done.append(e["result"])
                    cv.notify_all()

        waker = Waker(sink)
        with Stream({"page": job}, False, output, waker=waker) as s:
            s.command(dict(op="run", job="page", id="r"))
            time.sleep(wait)
            with cv:
                seen = len(wakes)
            row["early_wakes"] += seen
            if change:
                at = time.monotonic()
                STATE.update(change)
                with cv:
                    ok = cv.wait_for(lambda: len(wakes) > seen, 15)
                if ok:
                    row["wake_ms"].append(round((wakes[seen] - at) * 1000))
                else:
                    row["missed"] += 1
            if not done:
                at = time.monotonic()
                s.command(dict(op="cancel", job="page"))
                chrome("eval", "1")
                row["usable_ms"].append(round((time.monotonic() - at) * 1000))
                with cv:
                    cv.wait_for(lambda: done, 15)
            row["results"] += done
        waker.close(flush=False)
    if row["wake_ms"]:
        row["wake_median_ms"] = round(statistics.median(row["wake_ms"]))
    return row


def main():
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}/"
    paid = dict(value="Paid")
    opened = chrome(*sys.argv[2:], "open", base)
    if opened.returncode:
        sys.exit(opened.stdout + opened.stderr)
    try:
        cases = [
            ("quiet page, plain text changes", 4, paid, "", {}),
            ("no change for 20 s", 20, None, "", {}),
            ("payment redirects to a new page", 4, dict(paid, goto="/receipt"), "", {}),
            ("ticking clock, any change", 12, None, "?clock", {}),
        ]
        if "--plain" not in sys.argv:
            gone = dict(until_gone="Waiting for payment")
            cases.append(("ticking clock, until_gone", 12, paid, "?clock", gone))
        for name, wait, change, query, condition in cases:
            row = scenario(base, name, rounds, wait, change, query, **condition)
            print(json.dumps(row), flush=True)
    finally:
        chrome("done")


if __name__ == "__main__":
    main()
