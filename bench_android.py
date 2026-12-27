"""Watch a simulated Android phone through the installed android-use CLI. No device is touched.

python3 bench_android.py [--old-daemon]

ANDROID_USE_BIN names another client. --old-daemon ignores --observe, as releases
up to 0.6.3 do. The small server below keeps the 30 s lease of the real daemon, and a second
session keeps asking for the phone to see whether the watch gets in its way."""

import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
import use_live as live

WAITING, PAID = "待支付 ¥55.51", "支付成功"
S = {}
OLD = "--old-daemon" in sys.argv
LOCK = threading.Lock()


def screen():
    app = S.get("app", "shop.app")
    row = lambda kind, label, **k: dict(
        dict(kind=kind, label=label, rect=[0, 500, 400, 40], depth=1, enabled=True,
             visible=True, focused=False, password=False), **k)
    rows = [
        row("StaticText", time.strftime("%H:%M:%S"), identifier="com.android.systemui:id/clock"),
        row("StaticText", S["text"] if app == "shop.app" else "Chats"),
        row("StaticText", "Order 12"),
        row("TextField", "TYPED_SECRET", value="TYPED_SECRET"),
        row("StaticText", "HIDDEN", visible=False),
    ]
    if S.get("loading"):
        rows.append(row("ProgressIndicator", ""))
    return dict(ok=True, snapshot="s%d" % S["reads"], device="sim", app=app, elements=rows)


class Daemon(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200 if body["ok"] else 400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def refuse(self, code):
        self.reply(dict(ok=False, error=code, message="", outcome="not_sent", retry_safe=True))

    def lease(self):
        owner, now = self.headers["x-phone-owner"], time.monotonic()
        held, until = S.get("lease") or (owner, 0)
        if held != owner and until > now:
            return False
        S["lease"] = (owner, now + 30)
        return True

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with LOCK:
            if self.path != "/agent/release":
                S["acted"] = True
                return self.refuse("unexpected")
            if (S.get("lease") or [None])[0] not in (None, self.headers["x-phone-owner"]):
                return self.refuse("device_busy")
            S["lease"] = None
        self.reply(dict(ok=True, released=True))

    def do_GET(self):
        path, _, query = self.path.partition("?")
        with LOCK:
            if path != "/agent/elements" or query not in ("", "observe=true"):
                S["acted"] = True
                return self.refuse("unexpected")
            observed = bool(query) and not OLD
            if not observed and not self.lease():
                return self.refuse("device_busy")
            S["reads"] += 1
            time.sleep(0.15)
            if S.get("fault"):
                return self.refuse(S["fault"])
            view = screen()
        if observed:
            view["observed"] = True
        self.reply(view)


def other(cli, done):
    """Another session that uses the phone once a second and gives it back."""
    while not done.wait(1):
        for name in ("elements", "release"):
            p = subprocess.run(cli + [name], capture_output=True, text=True)
            if name == "elements":
                S["tries"] += 1
                S["refused"] += p.returncode != 0


def trial(port, name, want, script, seconds=14, share=False, **condition):
    S.clear()
    S.update(text=WAITING, reads=0, tries=0, refused=0)
    events, marks, done = [], {}, threading.Event()

    def play():
        for wait, change in script:
            time.sleep(wait)
            S.update(change)
            marks["last"] = time.monotonic()

    job = dict(kind="android", target=str(port), samples=2, wait_change_ms=seconds * 500, **condition)
    live.validate([job], False)
    threading.Thread(target=play, daemon=True).start()
    rival = threading.Thread(
        target=other,
        args=(["android-use", "--url", f"http://127.0.0.1:{port}", "--owner", "rival"], done),
    )
    if share:
        rival.start()
    live.run(job, lambda e: events.append((time.monotonic(), e)))
    done.set()
    if share:
        rival.join()
    at, last = events[-1]
    said = live.encode([e for _, e in events])
    row = dict(case=name, result=last["result"], errors=[e["error"] for _, e in events if "error" in e],
               reads=S["reads"])
    row["ok"] = (
        last["result"] == want
        and not S.get("acted")
        and (S.get("lease") or ["rival"])[0] == "rival"
        and "TYPED_SECRET" not in said
        and "HIDDEN" not in said
    )
    if last["result"] == "matched":
        row["after_ms"] = round(1000 * (at - marks["last"]))
    if share:
        row.update(rival_tries=S["tries"], rival_refused=S["refused"])
    print(live.encode(row), flush=True)
    return row["ok"]


def main():
    exe = os.environ.get("ANDROID_USE_BIN") or shutil.which("android-use")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Daemon)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_port
    gone, seen = dict(until_gone=WAITING), dict(until=PAID)
    with tempfile.TemporaryDirectory() as home:
        config = Path(home, ".android-use")
        config.mkdir()
        (config / "connection.json").write_text(
            json.dumps(dict(url=f"http://127.0.0.1:{port}", token="sim"))
        )
        (config / "connection.json").chmod(0o600)
        link = Path(home, "bin")
        link.mkdir()
        (link / "android-use").symlink_to(Path(exe).resolve())
        os.environ.update(HOME=home, PATH=f"{link}:{os.environ['PATH']}")
        away, back = dict(app="chat.app"), dict(app="shop.app")
        lock = dict(app="com.android.systemui")
        results = [
            trial(port, "paid, text gone", "matched", [(3, dict(text=PAID))], **gone),
            trial(port, "paid, text appears", "matched", [(3, dict(text=PAID))], **seen),
            trial(port, "nothing happens", "timeout", [], **gone),
            trial(port, "another app, still unpaid", "timeout", [(2, away), (6, back)], **gone),
            trial(port, "another app, paid on return", "matched",
                  [(2, away), (4, dict(back, text=PAID))], 20, **gone),
            trial(port, "loading, then the same text", "timeout",
                  [(2, dict(text="...", loading=True)), (4, dict(text=WAITING, loading=False))], **gone),
            trial(port, "lock screen for 6 s", "timeout", [(2, lock), (6, back)], **gone),
            trial(port, "screen off, then paid", "matched",
                  [(2, dict(fault="screen_unavailable")), (6, dict(fault=None, text=PAID))], 24, **gone),
            trial(port, "a session pays, then keeps the phone 5 s", "matched",
                  [(2, dict(lease=("rival", time.monotonic() + 9999), text=PAID)), (5, dict(lease=None))],
                  24, **gone),
            trial(port, "another session uses the phone", "matched",
                  [(12, dict(text=PAID))], 30, share=True, **gone),
            trial(port, "phone unreachable", "failed", [(2, dict(fault="runner_unreachable"))], 24, **gone),
            trial(port, "misspelled text", "failed", [], until_gone="待付款"),
        ]
    raise SystemExit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
