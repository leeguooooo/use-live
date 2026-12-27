#!/usr/bin/env python3
"""Bounded, local, multi-target CLI. No model or network service of its own."""

import argparse
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from concurrent import futures
from pathlib import Path


VERSION = "0.14.0"


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def require(condition):
    if not condition:
        raise ValueError("invalid plan")


def adb_identity(target):
    key = subprocess.check_output(
        ["adb", "-t", target, "shell", "getprop", "ro.serialno"],
        text=True,
        stderr=subprocess.PIPE,
        timeout=8,
    ).strip()
    require(key and key.lower() != "unknown")
    return key


LOCAL = {
    "thermo": ["thermo", "pulse", "--json"],
    "ocs": ["ocs", "who", "--json"],
    "sflow": ["sflow", "runs", "--json"],
    "mail": ["mail-use", "daemon", "status"],
}


def signal_view(kind, data):
    from collections import Counter

    if kind in ("ocs", "sflow"):
        rows = data["entries" if kind == "ocs" else "runs"]
        allowed = {
            "idle",
            "busy",
            "shell",
            "done",
            "cancelled",
            "blocked",
            "failed",
            "running",
            "waiting",
            "queued",
            "stopped",
            "paused",
            "error",
            "pending",
            "completed",
            "active",
        }
        counts = Counter(
            r["status"] if r.get("status") in allowed else "other" for r in rows
        )
        return dict(total=len(rows), states=dict(sorted(counts.items())))
    if kind == "mail":
        require(type(data["pong"]) is bool)
        result = dict(online=data["pong"])
        for key in ("syncs_attempted", "syncs_ok", "syncs_failed"):
            value = data["sync"][key]
            require(type(value) is int)
            result[key] = value
        return result
    allowed = {
        "nominal",
        "fair",
        "serious",
        "critical",
        "normal",
        "warning",
        "memory",
        "thermal",
        "cpu",
        "swap",
        "disk",
        "ok",
        "healthy",
        "pressure",
        "high",
        "low",
        "elevated",
    }
    result = {
        k: data[k] if data[k] in allowed else "other"
        for k in ("memory", "thermal", "verdict")
    }
    for k, step in (
        ("swapUsedMB", 256),
        ("batteryPercent", 5),
        ("diskFreeBytes", 2**30),
    ):
        v = data.get(k)
        if type(v) in (int, float):
            result[k + "Floor"] = int(v // step) * step
    return result


def event_keys(kind, record):
    require(isinstance(record, dict))
    if kind == "mail":
        if record.get("type") in ("ready", "connected", "watching", "started"):
            return []
        require(record.get("type") == "new_email")
        return [record["email"]["gid"]]
    if kind == "message":
        require(type(record["from_me"]) is bool)
        return [] if record["from_me"] else [record.get("guid") or record["id"]]
    if kind == "wechat":
        return [
            record.get("server_id")
            or record.get("msg_id")
            or record.get("msgId")
            or record.get("id")
        ]
    return [r["id"] for r in record["messages"]]


def event_stream(kind, source, emit):
    if kind in ("motion", "image"):
        from job_events import stream

        return stream(kind, source, emit)
    from collections import OrderedDict
    import hashlib

    seen = OrderedDict()
    count = 0
    for line in source:
        if len(line) > 1048576:
            raise ValueError()
        if not line.strip():
            continue
        incoming = 0
        for key in event_keys(kind, json.loads(line)):
            require(type(key) in (int, str) and str(key).strip() not in ("", "0"))
            digest = hashlib.sha256(str(key).encode()).digest()
            if digest not in seen:
                incoming += 1
                seen[digest] = None
                if len(seen) > 2048:
                    seen.popitem(last=False)
        if incoming:
            count += incoming
            emit(dict(kind=kind, new=incoming, total=count))
    return count


def check_view(test, view):
    require(isinstance(view, dict))
    if test == "wireless":
        require(view.get("verified_identity") is True and view.get("wireless") is True)
        return dict(check=test, attention=False, ios=view.get("ios"))
    if test == "low_battery":
        level, scale = view.get("level"), view.get("scale")
        require(
            type(level) is int
            and type(scale) is int
            and scale > 0
            and 0 <= level <= scale
        )
        attention = level * 100 < 20 * scale
    else:
        require(
            test == "drivable"
            and type(view.get("drivable")) is bool
            and view.get("ok", True) is True
        )
        attention = not view["drivable"]
    return dict(check=test, attention=attention)


def validate(plan, execute):
    require(isinstance(plan, list) and 1 <= len(plan) <= 8)
    seen = set()
    for job in plan:
        require(
            isinstance(job, dict)
            and set(job)
            <= {
                "kind",
                "target",
                "steps",
                "until",
                "until_gone",
                "reload_every",
                "expect_label",
                "expect_app",
                "samples",
                "interval",
                "status",
                "check",
                "wait_change_ms",
            }
        )
        k, t = job["kind"], job["target"]
        require(
            isinstance(t, str)
            and k in ("android", "iphone", "chrome", "switch", "adb", "chatgpt", *LOCAL)
        )
        if k in ("android", "adb"):
            require(
                t.isascii()
                and t.isdecimal()
                and str(int(t)) == t
                and 1 <= int(t) <= 65535
            )
        elif k == "switch":
            import ipaddress

            addr = ipaddress.IPv4Address(t)
            require(
                addr.is_private and not addr.is_loopback and not addr.is_unspecified
            )
        else:
            require(re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", t))
        require((k, t) not in seen)
        seen.add((k, t))
        n = job.get("samples", 1)
        require(
            type(n) is int and 1 <= n <= 600 and 0.2 <= job.get("interval", 1) <= 60
        )
        if "expect_app" in job:
            require(
                k == "iphone"
                and set(job)
                <= {"kind", "target", "steps", "samples", "interval", "expect_app"}
            )
            names = job["expect_app"]
            require(
                isinstance(names, list)
                and 1 <= len(names) <= 8
                and all(
                    isinstance(v, str) and v.strip() and len(v) <= 128 for v in names
                )
            )
            actions = job.get("steps", [])
            require(
                isinstance(actions, list)
                and (
                    not actions
                    or (
                        len(actions) == 2
                        and all(isinstance(x, dict) for x in actions)
                        and [x.get("kind") for x in actions]
                        == ["launch_app", "wait_for"]
                        and isinstance(actions[0].get("bundle"), str)
                        and actions[0]["bundle"].strip()
                        and actions[1].get("expect")
                        == {"present": [{"kind": "Application"}]}
                    )
                )
            )
        if "expect_label" in job:
            require(k in ("iphone", "android", "chrome", "switch"))
            require(
                not {
                    "status",
                    "check",
                    "until",
                    "until_gone",
                    "wait_change_ms",
                }.intersection(job)
            )
            require(
                isinstance(job["expect_label"], str)
                and job["expect_label"].strip()
                and len(job["expect_label"]) <= 512
            )
        if "wait_change_ms" in job:
            page = k == "chrome" and n > 1
            texts = {"until", "until_gone", "reload_every"} if page else set()
            if k in ("iphone", "android") and n > 1:
                # Without a text, iphone watches the connection and android the snapshot.
                texts = {"until", "until_gone"}
                page = bool(texts.intersection(job))
            require(
                set(job) <= {"kind", "target", "wait_change_ms", "samples"} | texts
                and k in ("iphone", "android", "chrome")
            )
            budget = job["wait_change_ms"]
            require(type(budget) is int and 1 <= budget <= (600000 if page else 15000))
        if "reload_every" in job:
            every = job["reload_every"]
            require("wait_change_ms" in job and type(every) is int)
            require(60 <= every <= 3600)
        if "until" in job:
            require(isinstance(job["until"], str) and job["until"].strip())
        if "until_gone" in job:
            require(
                "wait_change_ms" in job
                and "until" not in job
                and isinstance(job["until_gone"], str)
                and job["until_gone"].strip()
                and len(job["until_gone"]) <= 512
            )
        steps = job.get("steps", [])
        require(isinstance(steps, list) and len(steps) <= 24 and (not steps or execute))
        require(type(job.get("status", False)) is bool)
        if "check" in job:
            require(not steps and "until" not in job and "status" not in job)
            require(
                (k == "adb" and job["check"] == "low_battery")
                or (k in ("iphone", "android") and job["check"] == "drivable")
                or (
                    k == "iphone"
                    and job["check"] == "wireless"
                    and set(job) <= {"kind", "target", "check", "samples", "interval"}
                )
            )
            if k != "adb" and n > 1:
                require(job.get("interval", 1) >= 5)
        if k == "chatgpt":
            require(
                not steps
                and set(job) <= {"kind", "target", "samples", "interval"}
                and (n == 1 or job.get("interval", 1) >= 1)
            )
        if k in LOCAL:
            require(
                t == "local" and not steps and (n == 1 or job.get("interval", 1) >= 5)
            )
        if k == "adb":
            require(not steps)
        if job.get("status"):
            require(not steps and n == 1 and "until" not in job)
        for step in steps:
            if k == "chrome":
                require(
                    isinstance(step, list)
                    and len(step) == 2
                    and step[0] in ("click", "hover")
                    and re.fullmatch("@e[0-9]+", step[1])
                )
            elif k == "switch":
                require(
                    step
                    in ("A", "B", "X", "Y", "DUP", "DDOWN", "DLEFT", "DRIGHT", "L", "R")
                )
            else:
                require(
                    isinstance(step, dict)
                    and not any(
                        x in step
                        for x in (
                            "owner",
                            "instance",
                            "url",
                            "steps",
                            "confirm_checkout",
                        )
                    )
                )
                if k == "iphone":
                    require(
                        "type" not in step
                        and step["kind"]
                        in (
                            "swipe",
                            "scroll",
                            "wait_for",
                            "launch_app",
                            "back",
                            "tap_locator",
                            "tap_label",
                            "shortcut",
                        )
                    )
                    if step["kind"] == "shortcut":
                        require(step["name"] == "home")
                    if step["kind"] == "tap_label":
                        require(
                            isinstance(step["label"], str) and step["label"].strip()
                        )
                    if step["kind"] == "tap_locator":
                        require(isinstance(step["locator"], dict) and step["locator"])
                else:
                    require(
                        step["type"]
                        in (
                            "tap",
                            "scroll",
                            "swipe",
                            "wait_for",
                            "launch_app",
                            "home",
                            "back",
                        )
                    )
                    if step["type"] == "tap":
                        require(
                            "x" not in step
                            and "y" not in step
                            and (
                                ("element" in step and step.get("snapshot"))
                                or step.get("label")
                            )
                        )


def rejected(item, steps=None):
    if not isinstance(item, dict):
        return False
    if (
        item.get("ok") is False
        or item.get("success") is False
        or item.get("error")
        or item.get("outcome") == "unknown"
    ):
        return True
    if item.get("outcome") != "not_sent":
        return False
    # A completed Android wait-only batch reports not_sent because it dispatched no input.
    return not (
        steps
        and all(step.get("type") == "wait_for" for step in steps)
        and item.get("ok") is True
        and type(item.get("completed")) is int
        and item["completed"] == len(steps)
        and item.get("applied_actions") == 0
    )


def command(args, data=None, env=None, android_steps=None):
    p = subprocess.run(
        args, input=data or "", env=env, text=True, capture_output=True, timeout=30
    )
    if p.returncode:
        raise RuntimeError("backend exit %d" % p.returncode)
    obj = json.loads(p.stdout)
    for item in obj if isinstance(obj, list) else [obj]:
        if rejected(item, android_steps):
            raise RuntimeError("backend rejected")
    return obj


class Bridge:
    """One stdio MCP connection per iPhone instance. Never retry tool calls."""

    def __init__(self, target, *, inspect_batch=False, observer=False, full_rows=False):
        self.inspect_batch = inspect_batch
        self.target = target
        self.seq = 0
        exe = shutil.which("iphone-use-mcp") or str(
            Path.home() / "Applications/iPhoneUse.app/Contents/MacOS/iphone-use-mcp"
        )
        env = dict(os.environ, IPHONE_USE_MCP_PREWARM="0")
        if observer:
            env["IPHONE_USE_OBSERVER"] = "1"
        if inspect_batch or full_rows:
            env["IPHONE_USE_MCP_STRUCTURED"] = "full"
        self.p = subprocess.Popen(
            [exe],
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
        )
        self.buffer = b""
        try:
            self.rpc(
                "initialize",
                dict(
                    protocolVersion="2025-06-18",
                    capabilities={},
                    clientInfo=dict(name="use-live", version="0.1"),
                ),
            )
            self.rpc("notifications/initialized", {}, True)
        except BaseException:
            self.close()
            raise

    def rpc(self, method, params, notify=False):
        self.seq += 1
        msg = dict(jsonrpc="2.0", method=method, params=params)
        if not notify:
            msg["id"] = self.seq
        data = memoryview((encode(msg) + "\n").encode())
        while data:
            data = data[os.write(self.p.stdin.fileno(), data) :]
        # A wireless CoreDevice inventory refresh can outlive the usual 30 s
        # deadline. Only this read-only lookup gets the longer wait.
        budget = (
            65 if method == "tools/call" and params.get("name") == "phone_apps" else 30
        )
        deadline = time.monotonic() + budget
        while not notify:
            if b"\n" not in self.buffer:
                if not select.select(
                    [self.p.stdout], [], [], max(0, deadline - time.monotonic())
                )[0]:
                    raise TimeoutError()
                part = os.read(self.p.stdout.fileno(), 65536)
                if not part:
                    raise EOFError()
                self.buffer += part
                continue
            line, self.buffer = self.buffer.split(b"\n", 1)
            reply = json.loads(line)
            if reply.get("id") == self.seq:
                return reply["result"]

    def call(self, name, **args):
        r = self.rpc(
            "tools/call", dict(name=name, arguments=dict(instance=self.target, **args))
        )
        if r.get("isError"):
            raise RuntimeError("MCP error")
        texts = [i["text"] for i in r.get("content", []) if i.get("type") == "text"]
        routed = (r.get("_meta") or {}).get("iphone-use/instance")
        if routed is not None and routed != self.target:
            raise RuntimeError("wrong instance")
        if len(texts) > 1 and texts[0].startswith("instance: "):
            if texts[0].strip() != "instance: " + self.target:
                raise RuntimeError("wrong instance")
            texts.pop(0)
        obj = r.get("structuredContent") or texts
        if isinstance(obj, list) and len(obj) == 1:
            try:
                obj = json.loads(obj[0])
            except (ValueError, TypeError):
                pass
        if isinstance(obj, dict) and (
            obj.get("ok") is False
            or obj.get("error")
            or obj.get("outcome") in ("unknown", "not_sent")
        ):
            raise RuntimeError("phone rejected")
        if (
            self.inspect_batch
            and isinstance(obj, dict)
            and name in ("phone_run_steps", "phone_elements")
        ):
            # Keep the bridge's bounded text on the wire; use full fields only locally.
            text = "\n".join(texts)
            if text and not text.lstrip().startswith("{"):
                short = {
                    k: v
                    for k, v in obj.items()
                    if isinstance(v, (int, float, bool))
                    or (isinstance(v, str) and len(v) <= 256)
                }
                short["summary"] = text
                if name == "phone_run_steps" and settled_screen(obj, obj.get("settle")):
                    short["_whole"] = True
                return short
        return obj

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
        self.p.stdout.close()


def chrome_view(obj):
    # Wall clock measurements are not page changes.
    obj.pop("timing", None)
    data = obj["data"]
    if isinstance(data.get("settle"), dict):
        data["settle"].pop("waitedMs", None)
    return obj


STATUS = ["drivable", "released", "reconnecting", "setup_blocked_on", "runner"]


class Device:
    def __init__(self, job, *, bridge=None):
        self.kind, t = job["kind"], job["target"]
        self.wireless = job.get("check") == "wireless"
        if self.wireless:
            self.target = t
            return
        self.used = False
        self.env = None
        self.page = None
        if self.kind == "chatgpt":
            self.target = t
        elif self.kind in LOCAL:
            self.cli = LOCAL[self.kind]
        elif self.kind == "iphone":
            self.expected_app = job.get("expect_app")
            if bridge is not None:
                self.bridge = bridge
            elif "expect_label" in job or self.expected_app:
                self.bridge = Bridge(t, full_rows=True, observer=not job.get("steps"))
            elif "wait_change_ms" in job and {"until", "until_gone"}.intersection(job):
                self.bridge = Bridge(t, full_rows=True, observer=True)
            elif job.get("status") or "check" in job or "wait_change_ms" in job:
                self.bridge = Bridge(t, observer=True)
            elif (
                job.get("steps") and not job.get("until") and job.get("samples", 1) == 1
            ):
                self.bridge = Bridge(t, inspect_batch=True)
            else:
                self.bridge = Bridge(t)
            if "wait_change_ms" in job and {"until", "until_gone"}.intersection(job):
                from live_screen import Screen

                self.page = Screen(self.bridge, job.get("until"), job.get("until_gone"))
        elif self.kind == "adb":
            self.cli = ["adb", "-t", t, "shell"]
            self.stream = None
            self.buffer = b""
            if job.get("samples", 1) > 1:
                n = job["samples"]
                gap = float(job.get("interval", 1))
                require(type(n) is int and 1 < n <= 600 and 0.2 <= gap <= 60)
                self.timeout = 8 + gap
                script = f'i=0; while [ "$i" -lt {n} ]; do dumpsys battery; echo :end:; i=$((i+1)); [ "$i" -ge {n} ] || sleep {gap}; done'
                self.stream = subprocess.Popen(
                    self.cli + ["-T", script],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
        elif self.kind == "android":
            profile = Path.home() / ".config" / "use-live" / "android" / t
            self.env = dict(os.environ)
            self.env.pop("ANDROID_USE_TOKEN", None)
            if profile.is_dir():
                self.env["HOME"] = str(profile)
            self.cli = [
                "android-use",
                "--url",
                "http://127.0.0.1:" + t,
                "--owner",
                "live-" + uuid.uuid4().hex[:12],
            ]
            if "wait_change_ms" in job and {"until", "until_gone"}.intersection(job):
                from live_screen import AndroidScreen

                self.page = AndroidScreen(
                    lambda: self.cli, self.env, job.get("until"), job.get("until_gone")
                )
        elif self.kind == "chrome":
            from live_page import Page

            self.cli = ["chrome-use", "--session", t, "--json"]
            self.page = Page(
                self.cli,
                lambda: chrome_view(command(self.cli + ["snapshot", "-i", "-c"])),
                job.get("until"),
                job.get("until_gone"),
                job.get("reload_every"),
            )
        else:
            self.cli = ["switch-use", "--host", t, "--json"]

    def sample(self):
        if self.kind == "iphone":
            state = self.bridge.call("phone_status", fields=STATUS)
            return {k: state.get(k) for k in STATUS}
        state = self.request()
        if self.kind == "android":
            require(isinstance(state.get("snapshot"), str) and state["snapshot"])
            return {"snapshot": state["snapshot"]}
        return {k: state["data"][k] for k in ("origin", "snapshot")}

    def baseline(self, stop):
        """The state a subscription compares with. Without it the first change is lost."""
        return self.page.baseline(stop) if self.page else self.sample()

    def follow(self, ms, stop, previous):
        """Next state of a subscription, and its result once the watch is decided."""
        if self.page:
            return self.page.follow(ms, stop, previous)
        current = self.sample()
        if current == previous:
            current = self.watch(ms, stop, current)["status"]
        return current, None

    def watch(self, ms, stop, first=None):
        """Wait locally on legacy clients and select native watchers by advertised options."""
        fields = STATUS
        if self.kind == "iphone":
            tools = self.bridge.rpc("tools/list", {})["tools"]
            schema = next(
                t["inputSchema"] for t in tools if t["name"] == "phone_status"
            )
            if "wait_change_ms" in schema["properties"]:
                reply = self.bridge.call(
                    "phone_status", fields=fields, wait_change_ms=ms
                )
                require(reply["watch"]["state"] in ("changed", "unchanged"))
                return dict(
                    watch=reply["watch"],
                    status={k: reply["status"].get(k) for k in fields},
                )
        native = False
        if self.kind == "android":
            help_text = subprocess.check_output(
                ["android-use", "elements", "--help"],
                text=True,
                timeout=5,
                env=self.env,
            )
            native = "--wait-change-ms" in help_text

        if stop.is_set():
            raise InterruptedError()
        first = first or self.sample()
        if self.kind == "android" and native:
            if stop.is_set():
                raise InterruptedError()
            view = command(
                self.cli
                + [
                    "elements",
                    "--since",
                    first["snapshot"],
                    "--wait-change-ms",
                    str(ms),
                ],
                env=self.env,
            )
            require(
                view["watch"]["state"] in ("changed", "unchanged", "baseline_missing")
            )
            return dict(
                watch=dict(view["watch"], reads=view["watch"]["reads"] + 1),
                status=dict(snapshot=view["snapshot"]),
            )
        last = first
        reads = 1
        deadline = time.monotonic() + ms / 1000
        while (left := deadline - time.monotonic()) > 0.1:
            if stop.wait(min(0.5, left / 2)):
                raise InterruptedError()
            last = self.sample()
            reads += 1
            if last != first:
                break
        return dict(
            watch=dict(state="unchanged" if last == first else "changed", reads=reads),
            status=last,
        )

    def act_and_read(self, steps):
        # Retain full snapshot semantics and stop on any action error.
        snapshot = ["snapshot", "-i", "-c"]
        rows = command(self.cli + ["batch", "--bail"], encode([*steps, snapshot]))
        if (
            not isinstance(rows, list)
            or len(rows) != len(steps) + 1
            or any(row.get("success") is not True for row in rows)
            or rows[-1].get("command") != snapshot
            or not isinstance(rows[-1]["result"].get("snapshot"), str)
        ):
            raise RuntimeError("incomplete batch")
        return rows[:-1], chrome_view(
            dict(success=True, data=rows[-1]["result"], error=None)
        )

    def request(self, steps=None, status=False):
        if self.wireless:
            from wifi_guard import wireless_health

            require(status and not steps)
            return wireless_health(self.target)
        if self.kind == "chatgpt":
            from job_events import receipt

            return receipt(self.target)
        if self.kind in LOCAL:
            return signal_view(self.kind, command(self.cli))
        self.used |= not status
        if self.kind == "adb":
            if self.stream is None:
                text = subprocess.check_output(
                    self.cli + ["dumpsys", "battery"],
                    text=True,
                    stderr=subprocess.PIPE,
                    timeout=8,
                )
            else:
                data = self.buffer
                deadline = time.monotonic() + self.timeout
                while b":end:\n" not in data:
                    if not select.select(
                        [self.stream.stdout],
                        [],
                        [],
                        max(0, deadline - time.monotonic()),
                    )[0]:
                        raise TimeoutError()
                    part = os.read(self.stream.stdout.fileno(), 8192)
                    if not part or len(data) > 65536:
                        raise EOFError()
                    data += part
                data, self.buffer = data.split(b":end:\n", 1)
                text = data.decode()
            stats = {
                k: int(v)
                for k, v in re.findall(r"(?m)^ +([a-z]+): (-?[0-9]+) *$", text)
                if k in ("level", "scale", "status", "temperature", "voltage", "health")
            }
            if "level" not in stats:
                raise ValueError()
            return stats
        if self.kind == "iphone":
            if self.expected_app:
                return app_request(self.bridge, self.expected_app, steps)
            if steps:
                return self.bridge.call("phone_run_steps", steps=steps, observe=True)
            return self.bridge.call("phone_status" if status else "phone_elements")
        if status:
            return command(
                self.cli + (["tab", "list"] if self.kind == "chrome" else ["status"]),
                env=self.env,
            )
        if self.kind == "chrome":
            if steps:
                return command(self.cli + ["batch", "--bail"], encode(steps))
            view = self.page.snapshot()
            if self.page.until is not None:
                # The compact snapshot leaves out plain text such as an order status.
                view["data"]["text"] = self.page.text()
            return view
        if self.kind == "switch":
            return command(
                self.cli + (["--observe", "press", *steps] if steps else ["elements"])
            )
        return command(
            self.cli
            + (
                ["act", encode(dict(steps=steps, observe=True))]
                if steps
                else ["elements"]
            ),
            env=self.env,
            android_steps=steps,
        )

    def close(self):
        if self.wireless:
            return
        if self.kind == "iphone":
            try:
                if self.used:
                    self.bridge.call("phone_release_owner")
            finally:
                self.bridge.close()
        elif self.kind == "adb" and self.stream is not None:
            self.stream.stdin.close()
            if self.stream.poll() is None:
                self.stream.terminate()
            try:
                self.stream.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.stream.kill()
                self.stream.wait()
            self.stream.stdout.close()
        elif self.kind == "android" and self.used:
            command(self.cli + ["release"], env=self.env)


def delta(old, new, path=()):
    if old == new and encode(old) == encode(new):
        return []
    if type(old) == type(new) == dict:
        ops = [["delete", path + (key,)] for key in old if key not in new]
        for key, value in new.items():
            if key in old:
                ops.extend(delta(old[key], value, path + (key,)))
            else:
                ops.append(["set", path + (key,), value])
        return ops
    elif type(old) == type(new) == list and len(old) == len(new):
        keys = range(len(new))
    elif type(old) == type(new) == str and "\n" in new:
        a, b = old.split("\n"), new.split("\n")
        if len(a) == len(b):
            return [["line", path, i, v] for i, v in enumerate(b) if v != a[i]]
        return [["set", path, new]]
    else:
        return [["set", path, new]]
    return [op for k in keys for op in delta(old[k], new[k], path + (k,))]


def frame(previous, current, version):
    if previous is not None:
        patch = delta(previous, current)
        if not patch:
            return None
        change = dict(base=version, patch=patch)
        if len(encode(change).encode()) < 0.70 * len(
            encode(dict(full=current)).encode()
        ):
            return change
    return dict(full=current)


def settled_screen(view, settle):
    return (
        isinstance(settle, dict)
        and settle.get("settled") is True
        and not any(settle.get(k) for k in ("error", "stale", "sparse"))
        and isinstance(view, dict)
        and view.get("ok") is True
        and view.get("snapshot")
        and isinstance(view.get("elements"), list)
        and not any(k in view for k in ("delta", "baseline"))
        and not any(
            view.get(k) for k in ("truncated", "partial", "stale", "error", "alert")
        )
    )


def phone_receipt(job, receipt):
    if not isinstance(receipt, dict) or receipt.get("ok") is not True:
        return receipt, None
    if receipt.get("completed", len(job["steps"])) != len(job["steps"]):
        raise RuntimeError("incomplete phone batch")
    if job["kind"] == "android":
        view = receipt.get("observation")
        if settled_screen(view, receipt.get("settle")) and not receipt.get(
            "observation_error"
        ):
            return {k: v for k, v in receipt.items() if k != "observation"}, view
    if (
        job["kind"] == "iphone"
        and receipt.get("_whole") is True
        and not job.get("until")
        and job.get("samples", 1) == 1
    ):
        return {
            k: v for k, v in receipt.items() if k not in ("_whole", "summary")
        }, dict(snapshot=receipt["snapshot"], summary=receipt["summary"])
    return receipt, None


def app_matches(view, names):
    require(
        isinstance(view, dict)
        and not any(
            view.get(k) for k in ("error", "stale", "alert", "observation_omitted")
        )
        and view.get("ok") is not False
    )
    rows = view.get("elements")
    require(isinstance(rows, list))
    return any(
        row.get("kind") == "Application"
        and row.get("visible") is not False
        and row.get("label") in names
        for row in rows
    )


def app_request(bridge, names, steps):
    # The following read explicitly checks the foreground. Do not request
    # another full observation at the end of the batch, or replay any input.
    if steps:
        result = bridge.call("phone_run_steps", steps=steps, observe=False)
        require(
            isinstance(result, dict)
            and result.get("ok") is True
            and type(result.get("completed")) is int
            and result["completed"] == len(steps)
        )
        return dict(ok=True, completed=result["completed"])
    view = bridge.call(
        "phone_elements", scope="app", read_mode="bounded", max_depth=2, max_nodes=24
    )
    matched = app_matches(view, names)
    if not matched and view.get("partial"):
        # A truncated tree cannot prove absence. Only re-read; never re-launch.
        view = bridge.call("phone_elements", scope="app")
        matched = app_matches(view, names)
    return dict(matched=matched)


def label_evidence(kind, view, label):
    """Only match label-bearing entries. Never inspect instructions, links or notes."""
    require(isinstance(view, dict))
    if kind == "chrome":
        data = view["data"]
        require(not data.get("truncated") and not data.get("settleWarning"))
        rows = data["refs"].values()
        hits = sum(r.get("name") == label for r in rows)
    else:
        require(isinstance(view.get("elements"), list))
        if kind == "switch":
            require(view.get("settled") is True)
            hits = sum(row.get("text") == label for row in view["elements"])
        else:
            require(
                not any(
                    view.get(k)
                    for k in ("partial", "truncated", "stale", "error", "alert")
                )
                and "delta" not in view
                and "baseline" not in view
            )
            hits = sum(
                # iphone-use sends visible only when it is false.
                (row.get("visible") is True or (kind == "iphone" and "visible" not in row))
                and row.get("label") == label
                for row in view["elements"]
            )
    return dict(matches=hits, matched=hits > 0)


def run(job, emit, factory=Device, stop=None, *, cadence=None, before_action=None):
    stop = stop or threading.Event()
    start = time.monotonic()
    identity = dict(kind=job["kind"], target=job["target"])

    def send(**event):
        emit(dict(**identity, **event))

    dev = None
    phase = "connect"
    count = version = 0
    previous = None
    result = (
        "timeout"
        if {"until", "until_gone", "expect_label", "expect_app"}.intersection(job)
        else ("running" if job["kind"] == "chatgpt" else "complete")
    )
    try:
        dev = factory(job)
        if stop.is_set():
            raise InterruptedError()
        initial = None
        if job.get("steps"):
            phase = "action"
            if before_action is not None:
                before_action()
            if job["kind"] == "chrome":
                receipt, initial = dev.act_and_read(job["steps"])
            else:
                receipt = dev.request(job["steps"])
                if job["kind"] in ("android", "iphone"):
                    receipt, initial = phone_receipt(job, receipt)
                elif (
                    job["kind"] == "switch"
                    and isinstance(receipt, dict)
                    and receipt.get("settled") is True
                    and isinstance(receipt.get("elements"), list)
                    and isinstance(receipt.get("screenshot"), str)
                    and receipt["screenshot"]
                ):
                    # --observe already compared pixels and OCR. Keep the entire
                    # final frame once; a stable frame alone is no action proof.
                    initial = receipt
                    receipt = dict(settled=True, observation_seq=1)
            if "expect_label" in job:
                if job["kind"] in ("iphone", "android"):
                    require(
                        isinstance(receipt, dict)
                        and receipt.get("ok") is True
                        and type(receipt.get("completed")) is int
                        and receipt.get("completed") == len(job["steps"])
                    )
                    if job["kind"] == "iphone" and settled_screen(
                        receipt, receipt.get("settle")
                    ):
                        initial = receipt
                receipt = dict(accepted=True, steps=len(job["steps"]))
            send(receipt=receipt)
        phase = "observe"
        follow = "wait_change_ms" in job and job.get("samples", 1) > 1
        if follow:
            previous = dev.baseline(stop)
            version = 1
            send(seq=1, **frame(None, previous, 0))
        for i in range(job.get("samples", 1)):
            delay = cadence.delay if cadence else job.get("interval", 1)
            if stop.wait(
                delay
                if i and job["kind"] != "adb" and "wait_change_ms" not in job
                else 0
            ):
                raise InterruptedError()
            seen = None
            if follow:
                current, seen = dev.follow(job["wait_change_ms"], stop, previous)
            elif "wait_change_ms" in job:
                current = dev.watch(job["wait_change_ms"], stop)
            elif i == 0 and initial is not None:
                current = initial
            else:
                current = dev.request(status=job.get("status", False) or "check" in job)
            if current is None:
                raise ValueError()
            if "expect_label" in job:
                current = label_evidence(job["kind"], current, job["expect_label"])
            if "check" in job:
                current = check_view(job["check"], current)
            count += 1
            if (
                cadence
                and job["kind"] == "iphone"
                and isinstance(current, dict)
                and "elements" in current
            ):
                current = {
                    k: v
                    for k, v in current.items()
                    if k not in ("timing", "tree_returned_at_ms", "ax_stats")
                }
            event = frame(previous, current, version)
            if cadence:
                cadence.sample(event is not None)
            if event:
                version += 1
                send(seq=version, **event)
            previous = current
            if job["kind"] == "chatgpt" and current["state"] != "running":
                result = (
                    "complete"
                    if current["state"] == "completed"
                    and current["outcome"] == "completed"
                    else current["state"]
                )
                if result == "completed":
                    result = "unverified"
                break
            if ("expect_label" in job or "expect_app" in job) and current["matched"]:
                result = "matched"
                break
            if seen:
                result = seen
                break
            if "until" in job and not follow and contains(current, job["until"]):
                result = "matched"
                break
    except Exception as e:
        result = "unknown" if job.get("steps") else "failed"
        send(phase=phase, error=type(e).__name__, retry=False)
    finally:
        if dev:
            try:
                dev.close()
            except Exception:
                send(error="release_failed")
                result = "failed"
    send(
        result=result,
        **(
            {"attention": previous["attention"]}
            if "check" in job
            and count
            and isinstance(previous, dict)
            and "attention" in previous
            else {}
        ),
        **(
            {"moved": True}
            if isinstance(previous, dict) and previous.get("moved") is True
            else {}
        ),
        samples=count,
        frames=version,
        elapsed_ms=round((time.monotonic() - start) * 1000, 2),
    )
    return result in ("complete", "matched")


def contains(obj, text):
    if isinstance(obj, dict):
        return any(contains(v, text) for v in obj.values())
    if isinstance(obj, list):
        return any(contains(v, text) for v in obj)
    return isinstance(obj, str) and text in obj


def dispatch(plan, emit, factory=Device, stop=None):
    lock = threading.Lock()

    def output(event):
        with lock:
            emit(event)

    with futures.ThreadPoolExecutor(max_workers=min(4, len(plan))) as pool:
        return all(list(pool.map(lambda job: run(job, output, factory, stop), plan)))


def check_routes(plan):
    ids = [adb_identity(j["target"]) for j in plan if j["kind"] == "adb"]
    require(len(ids) == len(set(ids)))
    return tuple(ids)


def acquire(plan, stack):
    import fcntl
    import hashlib

    root = Path.home() / ".cache" / "use-live"
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    for job in plan:
        name = hashlib.sha256(encode([job["kind"], job["target"]]).encode()).hexdigest()
        fd = stack.enter_context((root / name).open("a"))
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def inventory_android():
    devices = subprocess.check_output(
        ["adb", "devices", "-l"], text=True, timeout=8, stderr=subprocess.PIPE
    )
    unique = {}
    errors = 0
    for line in devices.splitlines():
        match = re.search(r"^\S+\s+device\s+.*transport_id:(\d+)\b", line)
        if not match:
            continue
        target = match.group(1)
        try:
            identity = adb_identity(target)
        except (OSError, ValueError, subprocess.SubprocessError):
            errors += 1
            continue
        row = unique.setdefault(
            identity, dict(kind="adb", target=target, connections=0, usb=False)
        )
        row["connections"] += 1
        if " usb:" in line:
            row.update(usb=True, target=target)
    return dict(devices=list(unique.values()), unresolved=errors)


def inventory_iphone():
    bridge = Bridge("default", observer=True)
    try:
        r = bridge.rpc("tools/call", dict(name="phone_instances", arguments={}))
        if r.get("isError"):
            raise RuntimeError()
        rows = r["structuredContent"]["instances"]
        devices = []
        for info in rows:
            row = dict(
                kind="iphone",
                target=info["instance"],
                model=(info.get("device") or {}).get("model"),
            )
            for key in ("available", "drivable", "released", "human_handoff"):
                row[key] = info[key] if type(info.get(key)) is bool else None
            row["occupied"] = bool(info.get("owner"))
            devices.append(row)
        return dict(devices=devices)
    finally:
        bridge.close()


def inventory():
    results = {}
    for name, probe in (("iphone", inventory_iphone), ("adb", inventory_android)):
        try:
            results[name] = probe()
        except Exception as e:
            results[name] = {"error": type(e).__name__}
    return results


def wifi_interpreter():
    # Only this opt-in driver needs the local optional iOS dependency.
    import importlib.util

    py = Path.home() / ".local/pipx/venvs/pymobiledevice3/bin/python"
    if (
        importlib.util.find_spec("pymobiledevice3") is None
        and py.is_file()
        and os.access(py, os.X_OK)
        and Path(sys.executable) != py
        and Path(sys.prefix) != py.parent.parent
    ):
        os.execv(str(py), [str(py), "-E", *sys.argv])


def main():
    if sys.argv[1:2] == ["mcp"] or sys.argv[1:] == ["--mcp"]:
        from family import main as family_main

        return family_main(["mcp", *sys.argv[2:]])
    if sys.argv[1:2] == ["family"]:
        from family import main as family_main

        return family_main(sys.argv[2:])
    parser = argparse.ArgumentParser(
        description=__doc__,
        allow_abbrev=False,
        epilog="use-live family --help   Discover local tools and plan workflows.",
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        help="execute approved named jobs from an interactive NDJSON stream",
    )
    parser.add_argument("--version", action="version", version=VERSION)
    parser.add_argument(
        "--devices",
        action="store_true",
        help="discover iPhone instances and distinct authorized ADB targets without opening apps",
    )
    parser.add_argument(
        "--mcp",
        action="store_true",
        help="serve discovery or a fixed JSON plan over stdio. See use-live mcp --help",
    )
    parser.add_argument(
        "--events",
        choices=("mail", "message", "wechat", "discord", "image", "motion"),
        help="summarize incoming events or job progress from stdin without forwarding content",
    )
    parser.add_argument("plan", nargs="?", help="JSON plan file, or - for stdin")
    parser.add_argument(
        "--execute", action="store_true", help="allow explicit native action batches"
    )
    parser.add_argument(
        "--models", help="trusted model worker configuration for --stream"
    )
    parser.add_argument(
        "--wifi-only",
        action="store_true",
        help="require wireless CoreDevice transport for all iPhone targets in a stream",
    )
    parser.add_argument(
        "--wifi-apps",
        action="store_true",
        help="use a Wi-Fi launch catalog with local title, marker and PID checks",
    )
    parser.add_argument(
        "--policy",
        help="trusted intent bindings, feed permissions and local predictions",
    )
    parser.add_argument(
        "--voice",
        action="store_true",
        help="accept final speech transcripts on stdin, one phrase per line",
    )
    parser.add_argument(
        "--speak",
        action="store_true",
        help="opt in to fixed spoken status acknowledgements during a stream",
    )
    parser.add_argument(
        "--allow-add",
        action="store_true",
        help="accept add commands that register jobs while a stream runs",
    )
    parser.add_argument(
        "--wake-only",
        action="store_true",
        help="print only short wake notices during a stream, for an agent that watches stdout",
    )
    parser.add_argument(
        "--wake-ocs",
        metavar="ADDRESS",
        help="message this ocs session (or self) when a stream job changes or finishes",
    )
    args = parser.parse_args()
    if (args.allow_add or args.wake_only or args.wake_ocs) and not args.stream:
        parser.error("--allow-add, --wake-only and --wake-ocs require --stream")
    if args.allow_add and args.wifi_only:
        parser.error("--allow-add cannot be combined with --wifi-only")
    if args.speak and not args.stream:
        parser.error("--speak requires --stream")
    if args.policy and not args.stream:
        parser.error("--policy requires --stream")
    if args.voice and not args.policy:
        parser.error("--voice requires --policy")
    if args.wifi_apps and not (args.stream and args.wifi_only and args.execute):
        parser.error("--wifi-apps requires --stream --wifi-only --execute")
    if args.wifi_only and not args.stream:
        parser.error("--wifi-only requires --stream")
    if args.models and not args.stream:
        parser.error("--models requires --stream")
    if args.stream:
        if args.devices or args.events or args.mcp or not args.plan or args.plan == "-":
            parser.error("--stream requires a catalog file and a dedicated stdin")
        if args.wifi_apps:
            wifi_interpreter()
        from live_stream import serve

        return serve(
            args.plan,
            args.execute,
            args.models,
            args.wifi_only,
            args.wifi_apps,
            args.policy,
            args.voice,
            args.speak,
            args.allow_add,
            args.wake_only,
            args.wake_ocs,
        )
    if args.devices:
        if args.plan or args.events or args.mcp or args.execute:
            parser.error("--devices must be used alone")
        result = inventory()
        print(encode(result))
        return int(all("error" in source for source in result.values()))
    if args.events:
        if args.plan or args.execute or args.mcp:
            parser.error("event streams cannot run actions")
        try:
            event_stream(args.events, sys.stdin, lambda e: print(encode(e), flush=True))
        except (KeyError, ValueError, TypeError, AttributeError, RecursionError):
            parser.error("unsupported input event")
        return 0
    if args.mcp and args.plan == "-":
        parser.error("MCP needs a plan file")
    if not args.plan:
        parser.error("plan required")
    try:
        plan = json.loads(
            sys.stdin.read() if args.plan == "-" else Path(args.plan).read_text()
        )
        validate(plan, args.execute)
        if not args.mcp:
            check_routes(plan)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
        parser.error("invalid plan or actions without --execute")
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    if args.mcp:
        from mcp_live import serve

        return serve(plan, stop)
    from contextlib import ExitStack

    with ExitStack() as stack:
        try:
            acquire(plan, stack)
        except BlockingIOError:
            parser.error("target busy")
        return (
            0
            if dispatch(plan, lambda e: print(encode(e), flush=True), stop=stop)
            else 1
        )


if __name__ == "__main__":
    sys.exit(main())
