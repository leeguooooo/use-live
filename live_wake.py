"""Turn stream events into short wake notices. Never carry page text, inputs or targets."""

import json
import subprocess
import threading
import time
import use_live as live


class Waker:
    """Coalesce per task. A cancelled task never wakes; an uncertain delivery is never resent."""

    def __init__(self, sink, failed=None, delay=0.2, gap=5, slowest=300):
        self.sink = sink
        self.failed = failed or (lambda row, state: None)
        self.delay = delay
        self.gap = gap
        self.slowest = slowest
        self.gaps = {}
        self.pending = {}
        self.last = {}
        self.closing = False
        self.cv = threading.Condition()
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def event(self, e):
        # Called while the stream lock is held, so only record the notice here.
        ident = e.get("id")
        now = time.monotonic()
        with self.cv:
            if self.closing or ident is None:
                return
            if e["event"] == "data":
                if e["data"].get("seq", 0) < 2:
                    return
                row = self.pending.get(ident)
                if row is None:
                    # A page that never rests must not cost a model turn every few
                    # seconds. The final result is never held back.
                    last = self.last.get(ident)
                    gap = self.gaps.get(ident, self.gap)
                    if last is not None:
                        busy = now - last < 2 * gap
                        gap = min(gap * 2, self.slowest) if busy else self.gap
                        self.gaps[ident] = gap
                    due = max(now + self.delay, (last or 0) + gap)
                    row = dict(job=e["job"], state="changed", changes=0)
                    self.pending[ident] = (due, row)
                else:
                    row = row[1]
                row["changes"] += 1
            elif e["event"] == "done":
                self.last.pop(ident, None)
                self.gaps.pop(ident, None)
                if e["result"] in ("cancelled", "interrupted"):
                    self.pending.pop(ident, None)
                    return
                row = dict(job=e["job"], state=e["result"])
                if type(e.get("attention")) is bool:
                    row["attention"] = e["attention"]
                self.pending[ident] = (now + self.delay, row)
            else:
                return
            self.cv.notify_all()

    def drop(self, ident):
        with self.cv:
            self.pending.pop(ident, None)

    def loop(self):
        while True:
            with self.cv:
                while True:
                    now = time.monotonic()
                    ready = [
                        i
                        for i, (due, _) in self.pending.items()
                        if due <= now or self.closing
                    ]
                    if ready:
                        break
                    if self.closing:
                        return
                    self.cv.wait(
                        min((d for d, _ in self.pending.values()), default=now + 60)
                        - now
                    )
                ident = ready[0]
                row = dict(event="wake", id=ident, **self.pending.pop(ident)[1])
                if row["state"] == "changed":
                    self.last[ident] = time.monotonic()
            try:
                state = self.sink(row)
            except Exception:
                state = "unknown"
            if state not in (None, "accepted"):
                self.failed(row, state)

    def close(self, flush=True):
        with self.cv:
            if not flush:
                self.pending.clear()
            self.closing = True
            self.cv.notify_all()
        self.thread.join(20)


class Ocs:
    """Deliver through the installed ocs CLI. The receiver is fixed by the host at startup."""

    def __init__(self, address):
        if address == "self":
            info = subprocess.run(
                ["ocs", "whoami", "--json"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            address = json.loads(info.stdout)["id"]
        live.require(
            isinstance(address, str)
            and 0 < len(address) <= 128
            and address[0].isalnum()
            and not any(c.isspace() for c in address)
        )
        self.address = address

    def __call__(self, row):
        text = (
            f"[use-live] {row['job']}: {row['state']} (id {row['id']}). "
            "Read the source again before acting on this."
        )
        try:
            result = subprocess.run(
                ["ocs", "dm", self.address, text, "--as", "use-live", "--json"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            )
        except subprocess.TimeoutExpired:
            return "unknown"
        except OSError:
            return "failed"
        # ocs: 2 is stored but not woken, 3 is stored with an unknown outcome.
        return {0: "accepted", 2: "stored", 3: "unknown"}.get(
            result.returncode, "failed"
        )
