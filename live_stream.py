"""Ordered per-device streams. Only a validated alias can run; adding one needs host opt-in."""

import copy
import json
import re
import signal
import sys
import threading
import time
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
import use_live as live


def valid_name(name):
    return isinstance(name, str) and re.fullmatch("[a-zA-Z][a-zA-Z0-9_-]{0,47}", name)


def key(job):
    return job["kind"], job["target"]


def catalog_check(jobs, execute, empty=False):
    live.require(isinstance(jobs, dict) and (0 if empty else 1) <= len(jobs) <= 64)
    devices = {}
    for alias, job in jobs.items():
        live.require(valid_name(alias))
        live.validate([job], execute)
        devices[key(job)] = job
    live.require(len(devices) <= 8)
    return list(devices.values())


class Cadence:
    """Tighten after changes, back off on identical samples. Never schedule catch-up bursts."""

    def __init__(self, job):
        self.base = job.get("interval", 1)
        self.minimum = (
            5
            if job["kind"] in live.LOCAL or job.get("check") in ("drivable", "wireless")
            else 1
            if job["kind"] == "chatgpt"
            else 0.2
        )
        self.fast = max(self.minimum, self.base / 2)
        self.slow = min(60, self.base * 8)
        self.delay = self.fast
        self.same = 0
        self.changes = 0

    def sample(self, changed):
        self.same = 0 if changed else self.same + 1
        self.changes += int(changed)
        self.delay = min(self.slow, self.fast * (2 ** min(self.same, 4)))


@dataclass
class Work:
    name: str
    ident: str
    generation: int
    stop: threading.Event = field(default_factory=threading.Event)
    issued: bool = False
    acknowledged: bool = False


class Lane:
    def __init__(self, group, route):
        self.group = group
        self.route = route
        self.generation = 0
        self.paused = False
        self.uncertain = False
        self.active = None
        self.queue = deque()
        self.bridge = None
        self.held = None
        self.thread = threading.Thread(target=self.loop, daemon=True)
        self.thread.start()

    def discard(self):
        self.generation += 1
        if self.active:
            self.active.stop.set()
            if self.group.waker:
                self.group.waker.drop(self.active.ident)
        while self.queue:
            work = self.queue.popleft()
            self.group.event(work, "done", result="cancelled", issued=False)

    def factory(self, job, before_launch=None):
        if self.group.apps:
            from wifi_apps import Channel

            if self.held is None:
                self.held = Channel(job["target"])
            return self.held.borrow(self.group.apps[self.active.name], before_launch)
        if job.get("check") == "wireless":
            return live.Device(job)
        if self.group.wifi:
            gate = self.group.wifi
            gate.ready()
            device = self._device(job)

            class Wireless:
                def close(self):
                    device.close()

                def checked(self, call, *args, **kwargs):
                    gate.ready()
                    result = call(*args, **kwargs)
                    gate.ready()
                    return result

                def request(self, *args, **kwargs):
                    return self.checked(device.request, *args, **kwargs)

                def watch(self, *args, **kwargs):
                    return self.checked(device.watch, *args, **kwargs)

                def baseline(self, *args):
                    return self.checked(device.baseline, *args)

                def follow(self, *args):
                    return self.checked(device.follow, *args)

            return Wireless()
        return self._device(job)

    def _device(self, job):
        if self.group.factory:
            return self.group.factory(job)
        if job["kind"] == "adb":
            live.require(live.adb_identity(job["target"]) == self.group.ids[self.route])
        if job["kind"] not in ("iphone", "android"):
            return live.Device(job)
        if job["kind"] == "iphone" and not self.bridge:
            self.bridge = live.Bridge(
                job["target"],
                full_rows=True,
                observer=not self.group.controllers[self.route],
            )
        dev = live.Device(job, bridge=self.bridge)
        if self.held is None:
            self.held = dev
        elif job["kind"] == "android":
            dev.cli = self.held.cli
        held = self.held

        class Borrowed:
            def __getattr__(self, name):
                return getattr(dev, name)

            def close(self):
                held.used |= dev.used

        return Borrowed()

    def execute(self, work):
        group = self.group
        job = group.jobs[work.name]
        pace = (
            Cadence(job) if job["kind"] != "adb" and job.get("samples", 1) > 1 else None
        )
        terminal = {}

        def before():
            if group.wifi and job["kind"] == "iphone":
                group.wifi.ready()
            with group.cv:
                if (
                    work.stop.is_set()
                    or work.generation != self.generation
                    or self.uncertain
                ):
                    raise InterruptedError()
                work.issued = True

        def receive(row):
            with group.cv:
                if "result" in row:
                    terminal.update(row)
                    return
                if "receipt" in row:
                    work.acknowledged = True
                if not work.stop.is_set():
                    group.event(work, "data", data=row)

        live.run(
            job,
            receive,
            (lambda j: self.factory(j, before)) if group.apps else self.factory,
            work.stop,
            cadence=pace,
            before_action=None if group.apps else before,
        )
        with group.cv:
            if work.issued and not work.acknowledged:
                terminal["result"] = "unknown"
                self.uncertain = True
                self.paused = True
                self.discard()
            elif work.stop.is_set():
                terminal["result"] = "interrupted" if work.issued else "cancelled"
            if terminal.get("result") not in (
                "cancelled",
                "complete",
                "matched",
                "running",
            ):
                group.failed = True
            if pace:
                terminal["changes"] = pace.changes
                terminal["next_poll_ms"] = round(1000 * pace.delay)
            if (
                terminal.get("result") == "failed"
                and not job.get("steps")
                and self.bridge
            ):
                # A broken observer is recreated only by the next explicit request.
                if not self.group.controllers[self.route]:
                    try:
                        self.bridge.close()
                    except Exception:
                        group.emit(dict(event="release_failed", job=work.name))
                    self.bridge = None
                    self.held = None
            self.active = None
            group.event(
                work,
                "done",
                issued=work.issued,
                acknowledged=work.acknowledged,
                **terminal,
            )
            group.cv.notify_all()

    def loop(self):
        try:
            while True:
                with self.group.cv:
                    self.group.cv.wait_for(
                        lambda: self.group.closing or (self.queue and not self.paused)
                    )
                    if not self.queue and self.group.closing:
                        return
                    if self.paused:
                        continue
                    self.active = self.queue.popleft()
                    self.group.event(self.active, "started")
                self.execute(self.active)
        finally:
            if self.held:
                try:
                    self.held.close()
                except Exception:
                    self.group.failed = True
                    self.group.emit(
                        dict(
                            event="release_failed",
                            kind=self.route[0],
                            target=self.route[1],
                        )
                    )


class Stream:
    def __init__(
        self, jobs, execute, output, factory=None, addable=False, waker=None
    ):
        self.jobs = copy.deepcopy(jobs)
        self.plan = catalog_check(self.jobs, execute, empty=addable)
        self.can_act = execute
        self.addable = addable
        self.waker = waker
        self.factory = factory
        self.wifi = None
        self.apps = None
        self.output = output
        self.output_closed = False
        self.closing = False
        self.failed = False
        self.cv = threading.Condition()
        self.ids = {}
        self.controllers = {
            key(j): any(key(a) == key(j) and a.get("steps") for a in self.jobs.values())
            for j in self.plan
        }
        self.lanes = {}
        self.seen = set()
        self.results = {}
        self.predictor = None
        self.stack = ExitStack()
        self.t0 = time.monotonic()

    def emit(self, row):
        if self.output_closed:
            return
        if self.waker:
            self.waker.event(row)
        try:
            self.output(
                dict(at_ms=round((time.monotonic() - self.t0) * 1000, 2), **row)
            )
        except BrokenPipeError:
            with self.cv:
                self.output_closed = self.failed = self.closing = True
                for lane in self.lanes.values():
                    lane.discard()
                self.cv.notify_all()

    def event(self, w, event, **values):
        if event == "done":
            verdict = values["result"]
            if verdict == "complete" and "attention" in values:
                verdict = "attention" if values["attention"] else "matched"
            self.results[w.ident] = verdict
            if self.predictor:
                self.predictor(w, verdict)
        self.emit(
            dict(event=event, id=w.ident, job=w.name, generation=w.generation, **values)
        )

    def __enter__(self):
        try:
            live.acquire(self.plan, self.stack)
            ids = iter(live.check_routes(self.plan))
            self.ids = {key(j): next(ids) for j in self.plan if j["kind"] == "adb"}
            self.lanes = {key(j): Lane(self, key(j)) for j in self.plan}
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, typ, *_):
        self.close(cancel=typ is not None)

    def close(self, cancel=False):
        with self.cv:
            self.closing = True
            if cancel:
                for lane in self.lanes.values():
                    lane.discard()
            self.cv.notify_all()
        for lane in self.lanes.values():
            lane.thread.join()
        self.stack.close()

    def add(self, name, job):
        """Register one more job while others run. Same checks, locks and action consent."""
        live.require(self.addable and not self.wifi and not self.apps)
        job = copy.deepcopy(job)
        catalog_check({name: job}, self.can_act)
        route = key(job)

        def free():
            live.require(
                not self.closing and name not in self.jobs and len(self.jobs) < 64
            )

        def register():
            self.jobs[name] = job
            self.emit(dict(event="added", job=name, kind=job["kind"]))

        with self.cv:
            free()
            if route in self.lanes:
                # An observer connection must not be upgraded to a controller in place.
                live.require(not job.get("steps") or self.controllers[route])
                register()
                return
            live.require(len(self.lanes) < 8)
        with ExitStack() as held:
            try:
                live.acquire([job], held)
                ids = live.check_routes([job])
            except (OSError, live.subprocess.SubprocessError) as err:
                raise ValueError("target unavailable") from err
            with self.cv:
                free()
                live.require(route not in self.lanes and len(self.lanes) < 8)
                if ids:
                    live.require(ids[0] not in self.ids.values())
                    self.ids[route] = ids[0]
                self.controllers[route] = bool(job.get("steps"))
                self.lanes[route] = Lane(self, route)
                self.stack.push(held.pop_all())
                register()

    def command(self, msg):
        if isinstance(msg, dict) and msg.get("op") == "add":
            live.require(set(msg) == {"op", "job", "spec"})
            self.add(msg["job"], msg["spec"])
            return
        with self.cv:
            live.require(not self.closing and isinstance(msg, dict))
            op = msg["op"]
            name = msg["job"]
            lane = self.lanes[key(self.jobs[name])]
            if op in ("run", "replace"):
                ident = msg["id"]
                live.require(
                    set(msg) == {"op", "job", "id"}
                    and valid_name(ident)
                    and ident not in self.seen
                )
                live.require(
                    len(self.seen) < 4096
                    and not lane.paused
                    and (op == "replace" or len(lane.queue) < 32)
                )
                if op == "replace":
                    lane.discard()
                self.seen.add(ident)
                w = Work(name, ident, lane.generation)
                lane.queue.append(w)
                self.event(w, "queued")
            else:
                live.require(
                    set(msg) == {"op", "job"}
                    and op in ("pause", "resume", "cancel", "status")
                )
                if op in ("cancel", "pause"):
                    if op == "pause":
                        lane.paused = True
                    lane.discard()
                if op == "resume":
                    live.require(not lane.uncertain)
                    lane.paused = False
                self.emit(
                    dict(
                        event=op,
                        job=name,
                        generation=lane.generation,
                        paused=lane.paused,
                        uncertain=lane.uncertain,
                        queued=len(lane.queue),
                        active=lane.active.ident if lane.active else None,
                        in_flight=bool(
                            lane.active
                            and lane.active.issued
                            and not lane.active.acknowledged
                        ),
                    )
                )
            self.cv.notify_all()

    def wait(self, timeout=None):
        with self.cv:
            return self.cv.wait_for(
                lambda: all(not x.active and not x.queue for x in self.lanes.values()),
                timeout,
            )


def serve(
    path,
    execute,
    models=None,
    wifi_only=False,
    wifi_apps=False,
    policy=None,
    voice=False,
    speak=False,
    addable=False,
    wake_only=False,
    wake_ocs=None,
):
    lock = threading.Lock()

    feedback = None
    waker = None

    def stream_out(msg):
        if not wake_only or msg["event"] in ("ready", "release_failed"):
            out(msg)

    def out(msg):
        with lock:
            try:
                print(live.encode(msg), flush=True)
            except BrokenPipeError:
                import os

                with open(os.devnull, "w") as sink:
                    os.dup2(sink.fileno(), sys.stdout.fileno())
                raise
            if feedback:
                feedback.event(msg)

    def interrupt(*_):
        raise KeyboardInterrupt()

    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupt)
    try:
        if speak:
            from live_hub import Feedback

            feedback = Feedback()
        jobs = json.loads(Path(path).read_text())
        if wake_only or wake_ocs:
            from live_wake import Waker, Ocs

            waker = Waker(
                Ocs(wake_ocs) if wake_ocs else out,
                lambda row, state: out(
                    dict(event="wake_failed", id=row["id"], state=state)
                ),
            )
        if wifi_apps:
            live.require(execute and wifi_only)
            from wifi_apps import prepare, bind, WiredTarget

            specs = jobs
            jobs = prepare(specs)
            try:
                bind(catalog_check(jobs, execute))
            except WiredTarget:
                out(dict(event="wired_target_refused", issued=False))
                return 2
        if wifi_only:
            live.require(
                all(j["kind"] == "iphone" for j in catalog_check(jobs, execute))
            )
        with Stream(
            jobs, execute, stream_out, addable=addable, waker=waker
        ) as engine:
            if wifi_apps:
                engine.apps = specs
            elif wifi_only:
                from wifi_guard import Wifi

                names = {
                    j["target"] for j in jobs.values() if j.get("check") != "wireless"
                }
                if names:
                    engine.wifi = Wifi(names)
                    engine.wifi.ready(wake=True)
            router = None
            if models:
                from model_link import Coordinator

                router = Coordinator(engine, json.loads(Path(models).read_text()))
            cancel = True
            try:
                handler = router or engine
                if policy:
                    from live_hub import Hub

                    handler = Hub(engine, router, json.loads(Path(policy).read_text()))
                engine.emit(dict(event="ready", version=live.VERSION))
                if engine.output_closed:
                    return 1
                for num, line in enumerate(sys.stdin, 1):
                    if engine.output_closed:
                        break
                    try:
                        live.require(
                            len(line) <= (6000000 if policy and not voice else 65536)
                        )
                        if voice:
                            if not line.strip():
                                continue
                            if feedback:
                                feedback.stop()
                            msg = dict(op="intent", id=f"voice{num}", text=line.strip())
                        else:
                            msg = json.loads(line)
                            live.require(
                                isinstance(msg, dict)
                                and (len(line) <= 65536 or msg.get("op") == "push")
                            )
                        if msg == {"op": "stop"}:
                            break
                        live.require(isinstance(msg, dict))
                        handler.command(msg)
                    except (KeyError, TypeError, ValueError, RecursionError):
                        if not voice:
                            engine.failed = True
                        out(dict(event="unrecognized" if voice else "rejected"))
                else:
                    cancel = False
            finally:
                if router:
                    router.close(cancel)
                if cancel:
                    engine.close(cancel=True)
        if waker:
            waker.close()
        if feedback:
            feedback.close()
        return int(engine.failed)
    except KeyboardInterrupt:
        if feedback:
            feedback.stop()
        return 130
    except ImportError:
        out(dict(event="missing_legacy_driver"))
        return 2
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        RuntimeError,
        live.subprocess.SubprocessError,
    ):
        out(dict(event="invalid_catalog_or_target_busy"))
        return 2
