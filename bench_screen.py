"""Watch a simulated phone through the installed iphone-use-mcp. No real phone is touched.

python3 bench_screen.py

A temporary HOME holds one instance that points at the small server below, so the
bridge, the MCP program and its parsing are the real ones. Only the phone is not."""

import http.server
import json
import os
import plistlib
import shutil
import tempfile
import threading
import time
from pathlib import Path
import use_live as live

WAITING, PAID = "待支付 ¥55.51", "支付成功"
S = {}


def screen():
    app = S.get("app", "Shop")
    rows = [dict(kind="Application", label=app, rect=[0, 0, 400, 800], depth=0)]
    if S.get("loading"):
        rows.append(dict(kind="ActivityIndicator", label="In progress", rect=[0, 0, 9, 9], depth=1))
    text = S["text"] if app == "Shop" else "Chats"
    rows += [
        dict(kind="StaticText", label=text, rect=[0, 100, 400, 40], depth=1),
        dict(kind="StaticText", label="Order 12", rect=[0, 200, 400, 40], depth=1),
        dict(kind="TextField", label="Note", value="TYPED_SECRET", rect=[0, 300, 400, 40], depth=1),
        dict(kind="StaticText", label="HIDDEN", visible=False, rect=[0, 900, 400, 40], depth=1),
    ]
    view = dict(ok=True, snapshot="s%d" % S["reads"], elements=rows)
    if S.get("alert"):
        view["alert"] = dict(text="Allow?", buttons=["OK"])
    return view


class Daemon(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def reply(self, code, body):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        S["posts"].append(self.path)
        self.reply(200, dict(ok=True, owner=None))

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/agent/status":
            self.reply(200, dict(
                ok=True, backend="direct", drivable=not (S.get("released") or S.get("locked")),
                released=bool(S.get("released")), locked=bool(S.get("locked")),
                screen_private_secs=S.get("private", 0),
            ))
        elif path == "/agent/elements":
            S["reads"] += 1
            time.sleep(0.15)
            if S.get("released"):
                self.reply(503, dict(ok=False, error="released"))
            elif S.get("private") or S.get("locked"):
                self.reply(423, dict(ok=False, error="screen_private"))
            elif S.get("down"):
                self.reply(504, dict(ok=False, error="timeout"))
            else:
                self.reply(200, screen())
        else:
            self.reply(404, dict(ok=False))


def trial(name, want, script, seconds=14, **condition):
    S.clear()
    S.update(text=WAITING, reads=0, posts=[])
    events, marks = [], {}

    def play():
        for wait, change in script:
            time.sleep(wait)
            S.update(change)
            marks["last"] = time.monotonic()

    job = dict(kind="iphone", target="sim", samples=2, wait_change_ms=seconds * 500, **condition)
    live.validate([job], False)
    threading.Thread(target=play, daemon=True).start()
    live.run(job, lambda e: events.append((time.monotonic(), e)))
    at, last = events[-1]
    result = last["result"]
    errors = [e["error"] for _, e in events if "error" in e]
    said = live.encode([e for _, e in events])
    ok = (
        result == want
        and not S["posts"]
        and "TYPED_SECRET" not in said
        and "HIDDEN" not in said
    )
    row = dict(case=name, ok=ok, result=result, errors=errors, reads=S["reads"])
    if result == "matched":
        row["after_ms"] = round(1000 * (at - marks["last"]))
    print(live.encode(row), flush=True)
    return ok


def main():
    exe = shutil.which("iphone-use-mcp") or str(
        Path.home() / "Applications/iPhoneUse.app/Contents/MacOS/iphone-use-mcp"
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Daemon)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    gone, seen = dict(until_gone=WAITING), dict(until=PAID)
    with tempfile.TemporaryDirectory() as home:
        agents = Path(home, "Library/LaunchAgents")
        agents.mkdir(parents=True)
        label = "com.leeguoo.iphone-use.sim"
        plist = agents / (label + ".plist")
        env = dict(IPHONE_USE_PORT=str(server.server_port), IPHONE_USE_AGENT_TOKEN="sim")
        plist.write_bytes(plistlib.dumps(dict(Label=label, EnvironmentVariables=env)))
        plist.chmod(0o600)
        link = Path(home, "bin")
        link.mkdir()
        (link / "iphone-use-mcp").symlink_to(exe)
        os.environ.update(HOME=home, PATH=f"{link}:{os.environ['PATH']}")
        away, back = dict(app="Chat"), dict(app="Shop")
        results = [
            trial("paid, text gone", "matched", [(3, dict(text=PAID))], **gone),
            trial("paid, text appears", "matched", [(3, dict(text=PAID))], **seen),
            trial("nothing happens", "timeout", [], **gone),
            trial("another app, still unpaid", "timeout", [(2, away), (6, back)], **gone),
            trial("another app, paid on return", "matched",
                  [(2, away), (4, dict(back, text=PAID))], 20, **gone),
            trial("loading, then the same text", "timeout",
                  [(2, dict(text="...", loading=True)), (4, dict(text=WAITING, loading=False))], **gone),
            trial("system alert on top", "timeout",
                  [(2, dict(text="...", alert=True)), (5, dict(text=WAITING, alert=False))], **gone),
            trial("private for 6 s, then paid", "matched",
                  [(2, dict(private=30)), (6, dict(private=0, text=PAID))], 24, **gone),
            trial("locked for 6 s", "timeout", [(2, dict(locked=True)), (6, dict(locked=False))], 20, **gone),
            trial("released", "failed", [(2, dict(released=True))], **gone),
            trial("phone unreachable", "failed", [(2, dict(down=True))], 24, **gone),
            trial("misspelled text", "failed", [], until_gone="待付款"),
        ]
    raise SystemExit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
