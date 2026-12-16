"""Bounded event ingress, local intent routing and non-executing sequence predictions."""

import base64
import collections
import unicodedata
import zlib
import use_live as live
from live_stream import key, valid_name


def canonical(text):
    live.require(isinstance(text, str) and 0 < len(text) <= 256)
    result = " ".join(unicodedata.normalize("NFKC", text).casefold().split()).strip(
        " .!?。！？"
    )
    live.require(result)
    return result


def packed(data):
    return base64.b64encode(zlib.compress(data, 1)).decode("ascii")


class Topic:
    """A lost input invalidates the baseline until an explicit new epoch."""

    def __init__(self):
        self.epoch = 0
        self.reset()

    def reset(self):
        self.epoch += 1
        self.received = self.seq = 0
        self.previous = None
        self.shape = None
        self.lost = False

    def push(self, m):
        live.require(
            type(m["epoch"]) is int and m["epoch"] == self.epoch and not self.lost
        )
        n = m["seq"]
        live.require(type(n) is int and n > self.received)
        if n != self.received + 1:
            self.lost = True
            return dict(event="gap", expected=self.received + 1)
        if "pixels" in m:
            live.require(
                set(m) == {"op", "job", "epoch", "seq", "width", "height", "pixels"}
            )
            w, h = m["width"], m["height"]
            live.require(
                all(type(v) is int and 0 < v <= 4096 for v in (w, h))
                and w * h <= 1048576
            )
            live.require(isinstance(m["pixels"], str) and len(m["pixels"]) <= 5592408)
            state = base64.b64decode(m["pixels"], validate=True)
            live.require(len(state) == w * h * 4)
            shape = (w, h)
            same = self.shape == shape and state == self.previous
            frame = None
            if not same:
                frame = dict(width=w, height=h, rgba=packed(state))
                if self.shape == shape:
                    tiles = []
                    for y in range(0, h, 64):
                        for x in range(0, w, 64):
                            size = min(64, w - x) * 4
                            start = 4 * (y * w + x)
                            spans = range(start, start + 4 * w * min(64, h - y), 4 * w)
                            if any(
                                state[i : i + size] != self.previous[i : i + size]
                                for i in spans
                            ):
                                tiles.append(
                                    [
                                        x,
                                        y,
                                        packed(
                                            b"".join(state[i : i + size] for i in spans)
                                        ),
                                    ]
                                )
                    diff = dict(base=self.seq, tiles=tiles)
                    if len(live.encode(diff)) < len(live.encode(frame)):
                        frame = diff
        else:
            live.require(
                set(m) == {"op", "job", "epoch", "seq", "state"}
                and isinstance(m["state"], dict)
            )
            state = m["state"]
            live.require(len(live.encode(state).encode()) <= 65536)
            shape = "json"
            frame = live.frame(
                self.previous if self.shape == shape else None, state, self.seq
            )
        self.previous, self.shape, self.received = state, shape, n
        if frame is None:
            return None
        self.seq += 1
        return dict(event="change", seq=self.seq, source_seq=n, **frame)


class Hub:
    def __init__(self, s, router, conf):
        self.s = s
        self.router = router
        self.topics = {}
        self.phrases = {}
        self.transitions = collections.defaultdict(collections.Counter)
        self.last = {}
        self.used = set()
        live.require(
            isinstance(conf, dict)
            and set(conf) <= {"phrases", "feeds", "predict", "routes"}
        )
        live.require(
            type(conf.get("feeds", [])) is list
            and type(conf.get("phrases", {})) is dict
        )
        self.predict = conf.get("predict", False)
        live.require(type(self.predict) is bool)
        for name in conf.get("feeds", []):
            live.require(
                name in s.jobs and name not in self.topics and len(self.topics) < 8
            )
            self.topics[name] = Topic()
        for phrase, command in conf.get("phrases", {}).items():
            word = canonical(phrase)
            live.require(word not in self.phrases and len(self.phrases) < 256)
            live.require(
                set(command) == {"op", "jobs"}
                and command["op"]
                in ("run", "cancel", "pause", "resume", "replace", "status")
            )
            self.check_names(command["jobs"])
            self.phrases[word] = command
        self.routes = conf.get("routes", {})
        live.require(isinstance(self.routes, dict) and len(self.routes) <= 32)
        for name, options in self.routes.items():
            live.require(
                valid_name(name) and type(options) is dict and 1 <= len(options) <= 8
            )
            for code, jobs in options.items():
                live.require(
                    isinstance(code, str) and len(code) == 1 and code in "ABCDEFGH"
                )
                self.check_names(jobs)
        if self.predict:
            s.predictor = self.learn

    def check_names(self, names):
        live.require(
            type(names) is list
            and 1 <= len(names) <= 8
            and all(n in self.s.jobs for n in names)
        )
        live.require(len({key(self.s.jobs[n]) for n in names}) == len(names))

    def learn(self, w, result):
        route = key(self.s.jobs[w.name])
        prior = self.last.pop(route, None)
        if result != "matched":
            return
        if prior:
            self.transitions[prior][w.name] += 1
        self.last[route] = w.name
        counts = self.transitions[w.name]
        if counts:
            job, hits = counts.most_common(1)[0]
            if hits >= 2 and hits * 4 >= sum(counts.values()) * 3:
                self.s.emit(
                    dict(
                        event="prediction",
                        after=w.ident,
                        job=job,
                        support=hits,
                        executed=False,
                    )
                )

    def command(self, m):
        op = m["op"]
        s = self.s
        if op in ("push", "reset_feed"):
            name = m["job"]
            t = self.topics[name]
            if op == "reset_feed":
                live.require(set(m) == {"op", "job"})
                t.reset()
                response = dict(event="reset")
            else:
                response = t.push(m)
            if response:
                s.emit(dict(job=name, epoch=t.epoch, **response))
            return
        with s.cv:
            if op != "intent":
                (self.router or s).command(m)
                return
            live.require(
                set(m) <= {"op", "id", "text", "route", "final"}
                and m.get("final", True) is True
            )
            ident = m["id"]
            live.require(
                valid_name(ident)
                and len(ident) <= 36
                and ident not in self.used
                and len(self.used) < 1024
            )
            rule = self.phrases.get(canonical(m["text"]))
            if not rule:
                live.require(self.router is not None and m.get("route") in self.routes)
                self.router.command(
                    dict(
                        op="ask",
                        id=ident,
                        text=m["text"],
                        options=self.routes[m["route"]],
                    )
                )
                self.used.add(ident)
                return
            actions = []
            for i, n in enumerate(rule["jobs"]):
                cmd = dict(op=rule["op"], job=n)
                lane = s.lanes[key(s.jobs[n])]
                if cmd["op"] in ("run", "replace"):
                    cmd["id"] = f"{ident}_{i + 1}"
                    live.require(
                        not lane.paused
                        and cmd["id"] not in s.seen
                        and (cmd["op"] == "replace" or len(lane.queue) < 32)
                    )
                if cmd["op"] == "resume":
                    live.require(not lane.uncertain)
                actions.append(cmd)
            live.require(len(s.seen) + sum("id" in c for c in actions) <= 4096)
            self.used.add(ident)
            s.emit(
                dict(
                    event="intent",
                    id=ident,
                    role="local",
                    op=rule["op"],
                    tasks=[c["id"] for c in actions if "id" in c],
                    model_calls=0,
                )
            )
            for cmd in actions:
                s.command(cmd)


class Feedback:
    """Speak fixed acknowledgements only. Never speak screen data or a transcript."""

    words = {
        "pause": "Paused",
        "resume": "Ready",
        "cancel": "Cancelled",
        "matched": "Verified",
        "unknown": "Check the device",
        "failed": "Failed",
        "timeout": "Timed out",
        "unrecognized": "Unrecognized",
    }

    def __init__(self):
        import shutil, threading

        self.exe = shutil.which("say") or shutil.which("espeak")
        live.require(self.exe)
        self.lock = threading.Lock()
        self.child = None

    def stop(self):
        with self.lock:
            self._stop()

    def _stop(self):
        import subprocess

        p = self.child
        self.child = None
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(0.2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def event(self, row):
        import subprocess

        k = row.get("result") if row["event"] == "done" else row["event"]
        if k not in self.words:
            return
        with self.lock:
            self._stop()
            try:
                self.child = subprocess.Popen(
                    [self.exe, self.words[k]],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                self.child = None

    def close(self):
        import subprocess

        if self.child:
            try:
                self.child.wait(2)
            except subprocess.TimeoutExpired:
                self.stop()
