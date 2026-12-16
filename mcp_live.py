"""Stdio bridge for one immutable plan; the caller cannot inject commands or targets."""

import json
import sys
from contextlib import ExitStack
import use_live as live


class PlanTool:
    def __init__(self, plan, stop):
        self.plan = plan
        self.stop = stop
        self.action = any(job.get("steps") for job in plan)
        self.consumed = False
        self.ready = False
        self.protocol = "2025-06-18"
        self.adb_ids = None

    def invoke(self, method, params):
        if method == "initialize":
            self.ready = True
            version = params.get("protocolVersion")
            self.protocol = (
                version
                if version in ("2024-11-05", "2025-03-26", "2025-06-18")
                else "2025-06-18"
            )
            return dict(
                protocolVersion=self.protocol,
                capabilities=dict(tools={}),
                serverInfo=dict(name="use-live", version=live.VERSION),
            )
        if method == "ping":
            return {}
        if not self.ready:
            raise ValueError()
        if method == "tools/list":
            summary = [
                dict(
                    kind=j["kind"],
                    target=j["target"],
                    steps=len(j.get("steps", [])),
                    samples=j.get("samples", 1),
                )
                for j in self.plan
            ]
            return dict(
                tools=[
                    dict(
                        name="live_plan",
                        description=(
                            "Run approved actions once. "
                            if self.action
                            else "Observe the configured targets. "
                        )
                        + live.encode(summary),
                        inputSchema=dict(
                            type="object", properties={}, additionalProperties=False
                        ),
                        annotations=dict(
                            readOnlyHint=not self.action,
                            destructiveHint=self.action,
                            idempotentHint=not self.action,
                        ),
                    )
                ]
            )
        if method != "tools/call":
            raise NotImplementedError()
        if params.get("name") != "live_plan" or params.get("arguments", {}) != {}:
            raise ValueError()
        if self.consumed or self.stop.is_set():
            return self.reply(False, "plan inactive; inspect state before restarting")
        events = []
        remaining = 131072
        status_keys = {
            (j["kind"], j["target"])
            for j in self.plan
            if j.get("status") and j["kind"] in ("iphone", "android")
        }

        def record(e):
            # Limit the protocol output without modifying or replaying a device operation.
            nonlocal remaining
            if (e["kind"], e["target"]) in status_keys and "full" in e:
                body = e["full"]
                if not isinstance(body, dict) or not any(
                    type(body.get(k)) is bool for k in ("drivable", "ok")
                ):
                    raise ValueError()
                e = dict(
                    e,
                    full={
                        k: body[k]
                        for k in ("ok", "drivable", "ready", "runner_ready")
                        if type(body.get(k)) is bool
                    },
                )
            remaining -= len(live.encode(e).encode()) + 1
            if remaining < 0:
                return
            if len(events) < 256:
                events.append(e)
            elif len(events) == 256:
                events.append(dict(error="event_limit"))

        try:
            with ExitStack() as stack:
                live.acquire(self.plan, stack)
                ids = live.check_routes(self.plan)
                if self.adb_ids is None:
                    self.adb_ids = ids
                elif self.adb_ids != ids:
                    return self.reply(
                        False,
                        "ADB route changed; inspect devices and restart with an updated plan",
                    )
                self.consumed = self.action
                ok = live.dispatch(self.plan, record, stop=self.stop)
        except Exception:
            return self.reply(
                False, "target unavailable or plan interrupted; do not auto-retry"
            )
        result = live.encode(events)
        if remaining < 0 or len(events) > 256 or len(result.encode()) > 131072:
            return self.reply(
                False, "output limit exceeded; inspect state, do not replay actions"
            )
        return self.reply(ok, result)

    @staticmethod
    def reply(ok, text):
        return dict(isError=not ok, content=[dict(type="text", text=text)])

    def handle(self, line):
        reply = dict(jsonrpc="2.0", id=None)
        try:
            msg = json.loads(line)
            if (
                not isinstance(msg, dict)
                or msg.get("jsonrpc") != "2.0"
                or not isinstance(msg.get("method"), str)
            ):
                raise ValueError()
            if "id" not in msg:
                return None
            if type(msg["id"]) not in (int, str) or not isinstance(
                msg.get("params", {}), dict
            ):
                raise ValueError()
            reply["id"] = msg["id"]
            reply["result"] = self.invoke(msg["method"], msg.get("params", {}))
        except json.JSONDecodeError:
            reply["error"] = dict(code=-32700, message="Parse error")
        except (KeyError, TypeError, ValueError, RecursionError):
            reply["error"] = dict(code=-32602, message="Invalid request or arguments")
        except NotImplementedError:
            reply["error"] = dict(code=-32601, message="Method not found")
        return reply


def serve(plan, stop):
    tool = PlanTool(plan, stop)
    import signal

    def interrupt(*args):
        stop.set()
        if idle:
            raise SystemExit(0)

    idle = True
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, interrupt)
    while not stop.is_set():
        idle = True
        line = sys.stdin.readline()
        idle = False
        if not line or stop.is_set():
            break
        reply = tool.handle(line)
        if reply is not None:
            print(live.encode(reply), flush=True)
    return 0
