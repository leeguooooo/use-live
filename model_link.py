"""Persistent NDJSON model transports. Models select aliases only, never executable arguments."""

import json
import os
import select
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import use_live as live
from live_stream import key, valid_name


class Link:
    def __init__(self, argv):
        live.require(
            type(argv) is list
            and 1 <= len(argv) <= 32
            and all(isinstance(x, str) and x for x in argv)
        )
        self.argv = argv
        self.p = None
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.starts = 0
        self.buf = b""

    def abort(self):
        self.stopped.set()
        child = self.p
        if child is not None:
            child.terminate()

    def close(self):
        with self.lock:
            self._close()

    def _close(self):
        if self.p:
            p = self.p
            self.p = None
            self.buf = b""
            p.stdin.close()
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.terminate()
                try:
                    p.wait(2)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            p.stdout.close()

    def _read(self, deadline):
        while b"\n" not in self.buf:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([self.p.stdout], [], [], left)[0]:
                raise TimeoutError()
            part = os.read(self.p.stdout.fileno(), 8192)
            if not part:
                raise EOFError()
            self.buf += part
            live.require(len(self.buf) <= 65536)
        line, self.buf = self.buf.split(b"\n", 1)
        return json.loads(line)

    def ask(self, ident, prompt, delta=lambda _: None):
        with self.lock:
            live.require(not self.stopped.is_set())
            if self.p is None:
                self.p = subprocess.Popen(
                    self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0
                )
                self.starts += 1
            try:
                live.require(not self.stopped.is_set())
                start = time.monotonic()
                payload = (live.encode(dict(id=ident, prompt=prompt)) + "\n").encode()
                # One bounded write; never block the control thread on a stalled peer.
                live.require(len(payload) <= 4096)
                os.set_blocking(self.p.stdin.fileno(), False)
                live.require(os.write(self.p.stdin.fileno(), payload) == len(payload))
                text = ""
                first = None
                for _ in range(1024):
                    msg = self._read(start + 45)
                    live.require(msg["id"] == ident)
                    if msg["event"] == "delta":
                        piece = msg["text"]
                        live.require(
                            isinstance(piece, str) and len(text) + len(piece) <= 8192
                        )
                        if first is None:
                            first = round(1000 * (time.monotonic() - start), 2)
                        text += piece
                        delta(piece)
                        continue
                    live.require(msg["event"] == "done")
                    usage = msg["usage"]
                    live.require(
                        all(
                            type(usage.get(k)) is int and usage[k] >= 0
                            for k in ("input", "output", "cached")
                        )
                        and usage["cached"] <= usage["input"]
                    )
                    return dict(
                        text=text,
                        usage={k: usage[k] for k in ("input", "output", "cached")},
                        first_ms=first,
                        ms=round((time.monotonic() - start) * 1000, 2),
                        connection=self.starts,
                    )
                raise ValueError()
            except BaseException:
                self._close()
                raise


class Coordinator:
    """Two independent persistent role connections plus a local verifier."""

    def __init__(self, stream, config):
        live.require(set(config) == {"planner", "judge"})
        self.stream = stream
        self.links = {k: Link(config[k]) for k in config}
        self.pools = {k: ThreadPoolExecutor(max_workers=1) for k in config}
        self.pending = threading.BoundedSemaphore(8)
        self.closed = False
        self.ids = set()
        self.totals = dict(input=0, output=0, cached=0, calls=0, failed=0)

    def command(self, msg):
        s = self.stream
        if msg["op"] not in ("ask", "review"):
            s.command(msg)
            return
        ident = msg["id"]
        with s.cv:
            live.require(
                not self.closed
                and valid_name(ident)
                and len(ident) <= 36
                and ident not in self.ids
                and len(self.ids) < 1024
            )
            if msg["op"] == "ask":
                live.require(
                    set(msg) == {"op", "id", "text", "options"}
                    and isinstance(msg["text"], str)
                    and msg["text"].strip()
                    and len(msg["text"].encode()) <= 1400
                )
                choices = msg["options"]
                live.require(type(choices) is dict and 1 <= len(choices) <= 8)
                aliases = set()
                lines = []
                for code, names in choices.items():
                    live.require(
                        code in "ABCDEFGH"
                        and len(code) == 1
                        and type(names) is list
                        and names
                        and all(n in s.jobs for n in names)
                    )
                    live.require(len(names) == len({key(s.jobs[n]) for n in names}))
                    aliases.update(names)
                    lines.append(code + " = " + ", ".join(names))
                epochs = {n: s.lanes[key(s.jobs[n])].generation for n in aliases}
                for n in aliases:
                    live.require(not s.lanes[key(s.jobs[n])].paused)
                prompt = "Task: " + msg["text"] + "\nOptions:\n" + "\n".join(lines)
                live.require(len(live.encode(prompt).encode()) <= 3500)
                role = "planner"
            else:
                live.require(set(msg) <= {"op", "id", "tasks", "audit"})
                names = msg["tasks"]
                live.require(
                    isinstance(names, list)
                    and 1 <= len(names) <= 8
                    and all(n in s.results for n in names)
                )
                live.require(type(msg.get("audit", False)) is bool)
                results = [s.results[n] for n in names]
                if not msg.get("audit") and all(x == "matched" for x in results):
                    self.ids.add(ident)
                    s.emit(
                        dict(
                            event="review",
                            role="local",
                            id=ident,
                            verdict="matched",
                            model_calls=0,
                        )
                    )
                    return
                prompt = "\n".join(
                    f"Target {i + 1}: {r}" for i, r in enumerate(results)
                )
                role = "judge"
                epochs = {}
            live.require(self.pending.acquire(blocking=False))
            self.ids.add(ident)
            self.pools[role].submit(self._request, role, ident, prompt, msg, epochs)

    def _request(self, role, ident, prompt, msg, epochs):
        s = self.stream
        parts = ""
        submitted = False

        def choose(code):
            nonlocal submitted
            live.require(code in msg["options"])
            selected = msg["options"][code]
            with s.cv:
                if self.closed or s.closing:
                    return
                # A manual redirect invalidates only that lane's older model decision.
                eligible = []
                for i, name in enumerate(selected):
                    lane = s.lanes[key(s.jobs[name])]
                    if lane.paused or lane.generation != epochs[name]:
                        s.emit(dict(event="superseded", id=ident, job=name))
                        continue
                    task_id = f"{ident}_{i + 1}"
                    live.require(task_id not in s.seen and len(lane.queue) < 32)
                    eligible.append((name, task_id))
                live.require(len(s.seen) + len(eligible) <= 4096)
                s.emit(
                    dict(
                        event="selected",
                        id=ident,
                        code=code,
                        tasks=[item[1] for item in eligible],
                    )
                )
                for name, task_id in eligible:
                    s.command(dict(op="run", id=task_id, job=name))
                submitted = True

        def delta(piece):
            nonlocal parts
            if role != "planner" or submitted:
                return
            parts += piece
            if "\n" in parts:
                code = parts.partition("\n")[0].strip()
                if code in msg["options"]:
                    choose(code)

        try:
            with s.cv:
                if self.closed:
                    return
            result = self.links[role].ask(ident, prompt, delta)
            text = result.pop("text").strip()
            with s.cv:
                self.totals["calls"] += 1
                for k, v in result["usage"].items():
                    self.totals[k] += v
                s.emit(dict(event="model_done", id=ident, role=role, **result))
                if role == "planner" and not submitted:
                    choose(text.splitlines()[0].strip() if text else "")
                elif role == "judge":
                    # No model output is an execution receipt. Never override the device verdict.
                    s.emit(
                        dict(event="review", id=ident, role=role, advisory=text[:256])
                    )
        except Exception as exc:
            with s.cv:
                self.totals["failed"] += 1
                s.failed = True
                s.emit(
                    dict(
                        event="model_error",
                        id=ident,
                        role=role,
                        error=type(exc).__name__,
                        submitted=submitted,
                        retry=False,
                    )
                )
        finally:
            self.pending.release()

    def close(self, cancel=False):
        if cancel:
            with self.stream.cv:
                self.closed = True
                for lane in self.stream.lanes.values():
                    lane.discard()
            for link in self.links.values():
                link.abort()
        for pool in self.pools.values():
            pool.shutdown(wait=True, cancel_futures=cancel)
        self.closed = True
        for link in self.links.values():
            link.close()
        self.stream.emit(dict(event="model_totals", **self.totals))
