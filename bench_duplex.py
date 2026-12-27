"""Real MCP process against fake pages: page change to wake, and change of mind to switch.

No browser, phone, account or network. Usage: python3 bench_duplex.py [rounds] [--ocs ADDRESS]
"""

import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FAKE_CHROME = """#!/usr/bin/env python3
import json, os, sys, time
from pathlib import Path
page = Path(os.environ["BENCH_PAGES"]) / sys.argv[sys.argv.index("--session") + 1]
if "eval" in sys.argv:
    text = page.read_text()
    result = json.dumps([text, text, "https://example.test/" + page.name, False])
    print(json.dumps(dict(success=True, data=dict(result=result))))
elif "wait" in sys.argv:
    condition = sys.argv[sys.argv.index("--fn") + 1]
    previous = json.loads(condition.rsplit(".v!==", 1)[1])
    ms = int(sys.argv[sys.argv.index("--timeout") + 1])
    end = time.monotonic() + ms / 1000
    while page.read_text() == previous:
        if time.monotonic() >= end:
            print(json.dumps(dict(success=False, error=f"Wait timed out after {ms}ms")))
            sys.exit(1)
        time.sleep(0.02)
    print(json.dumps(dict(success=True)))
else:
    print(json.dumps(dict(success=True, data=dict(origin="https://example.test", snapshot=page.read_text()))))
"""
FAKE_OCS = """#!/usr/bin/env python3
import json, os, sys, time
with open(os.environ["BENCH_WAKES"], "a") as f:
    f.write(json.dumps(dict(at=time.time(), text=sys.argv[3])) + "\\n")
"""


class Client:
    def __init__(self, env, address):
        self.p = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("use_live.py")), "mcp"]
            + ["--allow-add", "--wake-ocs", address],
            env=env,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.n = 0
        self.rpc("initialize", dict(protocolVersion="2025-06-18"))

    def rpc(self, method, params):
        self.n += 1
        msg = dict(jsonrpc="2.0", id=self.n, method=method, params=params)
        self.p.stdin.write(json.dumps(msg) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())["result"]

    def call(self, name, **arguments):
        r = self.rpc("tools/call", dict(name=name, arguments=arguments))
        if r["isError"]:
            raise RuntimeError(name + r["content"][0]["text"])
        return r["structuredContent"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)


def update(page, text):
    tmp = page.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(page)


def wakes(log):
    return [json.loads(x) for x in log.read_text().splitlines()]


def wait(check, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        if found := check():
            return found
        time.sleep(0.005)
    raise TimeoutError()


def main():
    rounds = int(sys.argv[1]) if sys.argv[1:2] and sys.argv[1].isdigit() else 5
    real = sys.argv[sys.argv.index("--ocs") + 1] if "--ocs" in sys.argv else None
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pages, tools, log = root / "pages", root / "bin", root / "wakes"
        for d in (pages, tools):
            d.mkdir()
        log.touch()
        fakes = {"chrome-use": FAKE_CHROME} | ({} if real else {"ocs": FAKE_OCS})
        for name, code in fakes.items():
            (tools / name).write_text(code)
            (tools / name).chmod(0o755)
        env = dict(
            os.environ,
            PATH=f"{tools}:{os.environ['PATH']}",
            BENCH_PAGES=str(pages),
            BENCH_WAKES=str(log),
        )
        if not real:
            env["HOME"] = tmp
        for name in ("order", "shop1", "shop2"):
            (pages / name).write_text("status: waiting")
        c = Client(env, real or "fixture")
        wake, switch, extra = [], [], 0
        try:
            watch = dict(kind="chrome", samples=600, wait_change_ms=2000)
            c.call("live_add", job="order", target="order", **watch)
            for name in ("shop1", "shop2"):
                c.call("live_add", job=name, target=name, **watch)
            c.call("live_add", job="another", kind="chrome", target="shop1")
            for i in range(rounds):
                update(pages / "order", f"status: waiting {i}")
                c.call(
                    "live_run",
                    run_id=f"r{i}",
                    jobs=["order", "shop1", "shop2"],
                    wait_ms=0,
                )
                time.sleep(2.5)
                before = 0 if real else len(wakes(log))
                changed = time.time()
                update(pages / "order", f"status: done {i}")
                if real:
                    time.sleep(3)
                    print(json.dumps(dict(changed_at=changed)))
                else:
                    row = wait(lambda: wakes(log)[before:])[0]
                    assert "order: changed" in row["text"], row
                    wake.append(row["at"] - changed)
                start = time.time()
                c.call("live_replace", run_id=f"n{i}", job="another", wait_ms=0)
                wait(
                    lambda: c.call("live_status", run_id=f"n{i}", wait_ms=1500)[
                        "finished"
                    ]
                )
                switch.append(time.time() - start)
                states = {
                    r["job"]: r["state"]
                    for r in c.call("live_status", run_id=f"r{i}")["jobs"]
                }
                assert states["shop1"] == "cancelled" and states["shop2"] == "started"
                c.call("live_cancel", run_id=f"r{i}")
                wait(lambda: c.call("live_status", run_id=f"r{i}")["finished"])
                time.sleep(0.3)
                if not real:
                    mine = [w["text"] for w in wakes(log)[before:]]
                    extra += sum("shop" in t or f"(id r{i}_0)" in t for t in mine) - 1
        finally:
            c.close()
        result = dict(rounds=rounds, unexpected_wakes=extra)
        for name, rows in (("change_to_wake_s", wake), ("switch_s", switch)):
            if rows:
                result[name] = dict(
                    median=round(statistics.median(rows), 3), max=round(max(rows), 3)
                )
        print(json.dumps(result))
        if extra:
            raise SystemExit("unexpected or duplicate wakes")


if __name__ == "__main__":
    main()
