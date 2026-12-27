import json
import threading
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import use_live as live


class Tests(unittest.TestCase):
    def test_preflight(self):
        action = dict(kind="android", target="44322", steps=[dict(type="home")])
        live.validate([action], True)
        for plan, allow in [
            ([action], False),
            ([action, action], True),
            ([dict(action, target="044322")], True),
            ([dict(action, steps=[dict(type="tap", x=0, y=0)])], True),
            ([dict(kind="chrome", target="x", steps=[["click", "--help"]])], True),
            ([dict(kind="adb", target="1", steps=[dict(type="home")])], True),
        ]:
            with self.assertRaises(ValueError):
                live.validate(plan, allow)

    def test_alias(self):
        with (
            patch.object(live, "adb_identity", return_value="one"),
            self.assertRaises(ValueError),
        ):
            live.check_routes([dict(kind="adb", target=t) for t in ("1", "2")])

    def test_lock(self):
        plan = [dict(kind="chrome", target="use-live-lock-fixture")]
        with ExitStack() as a, ExitStack() as b:
            live.acquire(plan, a)
            with self.assertRaises(BlockingIOError):
                live.acquire(plan, b)

    def test_rebuild(self):
        prev = None
        seq = 0
        for i in [0, 1, 1, 2, 3, 4]:
            now = dict(
                refs={f"e{i}": "Counter"},
                rows=[
                    dict(id=j, value=(j if j != 2 else i)) for j in range(30 + i // 3)
                ],
                text="a\nb\n" + str(i),
            )
            event = live.frame(prev, now, seq)
            if event:
                seq += 1
                if "full" in event:
                    state = json.loads(live.encode(event["full"]))
                else:
                    self.assertEqual(event["base"], seq - 1)
                    for op, path, *args in event["patch"]:
                        node = state
                        for key in path[:-1]:
                            node = node[key]
                        if op == "delete":
                            del node[path[-1]]
                        elif op == "line":
                            lines = node[path[-1]].split("\n")
                            lines[args[0]] = args[1]
                            node[path[-1]] = "\n".join(lines)
                        else:
                            node[path[-1]] = args[0]
            self.assertEqual(now, state)
            prev = now
        self.assertEqual(seq, 5)
        self.assertIn("full", live.frame(["x"] * 50, ["y"] * 50, 1))

    def test_parallel_isolation(self):
        barrier = threading.Barrier(2, timeout=2)
        calls = []

        class Fake:
            def __init__(self, j):
                self.t = j["target"]

            def request(self, steps=None, status=False):
                if steps:
                    barrier.wait()
                if steps:
                    calls.append(self.t)
                    if self.t == "1":
                        raise TimeoutError()
                return dict(text="done")

            def close(self):
                pass

        events = []
        plan = [
            dict(kind="android", target=t, steps=[dict(type="home")], until="done")
            for t in ("1", "2")
        ]
        self.assertFalse(live.dispatch(plan, events.append, Fake))
        self.assertEqual(sorted(calls), ["1", "2"])
        self.assertEqual(
            {e["target"]: e["result"] for e in events if "result" in e},
            {"1": "unknown", "2": "matched"},
        )

    def test_stop(self):
        stop = threading.Event()
        stop.set()
        with patch.object(live, "Device") as dev:
            self.assertFalse(
                live.run(dict(kind="android", target="1"), lambda _: None, dev, stop)
            )
            dev.return_value.request.assert_not_called()

    @patch.object(live, "command", return_value={})
    def test_native_routes(self, cmd):
        for kind, target, steps, flag in [
            ("android", "44322", [dict(type="home")], "act"),
            ("chrome", "demo", [["hover", "@e1"]], "--bail"),
            ("switch", "192.168.1.12", ["DUP"], "--observe"),
        ]:
            j = dict(kind=kind, target=target, steps=steps)
            live.validate([j], True)
            dev = live.Device(j)
            dev.request(steps)
            argv = cmd.call_args.args[0]
            self.assertIn(flag, argv)
            self.assertIn(target, " ".join(argv))
            dev.close()

    @patch.object(live, "Bridge")
    def test_instance(self, bridge):
        d = live.Device(dict(kind="iphone", target="qa"))
        steps = [dict(kind="shortcut", name="home")]
        live.validate([dict(kind="iphone", target="qa", steps=steps)], True)
        with self.assertRaises((ValueError, KeyError)):
            live.validate(
                [dict(kind="iphone", target="qa", steps=[dict(type="home")])], True
            )
        d.request(steps)
        d.request()
        d.close()
        bridge.assert_called_once_with("qa")
        self.assertEqual(
            [c.args[0] for c in bridge.return_value.call.call_args_list],
            ["phone_run_steps", "phone_elements", "phone_release_owner"],
        )


class BatchChecks(unittest.TestCase):
    @patch.object(live, "command")
    def test_chrome_batch(self, cmd):
        job = dict(
            kind="chrome", target="qa", steps=[["click", "@e7"]], until="Counter 1"
        )
        cmd.return_value = [
            dict(success=True, command=["click", "@e7"], result={"clicked": True}),
            dict(
                success=True,
                command=["snapshot", "-i", "-c"],
                result=dict(snapshot="Counter 1"),
            ),
        ]
        events = []
        self.assertTrue(live.run(job, events.append))
        self.assertEqual(cmd.call_count, 1)
        self.assertEqual(
            json.loads(cmd.call_args.args[1]),
            [["click", "@e7"], ["snapshot", "-i", "-c"]],
        )
        self.assertEqual(len(events[0]["receipt"]), 1)
        self.assertEqual(events[-1]["result"], "matched")
        cmd.return_value.pop()
        events.clear()
        self.assertFalse(live.run(job, events.append))
        self.assertEqual(cmd.call_count, 2)
        self.assertEqual(events[-1]["result"], "unknown")

    def test_phone_fallback(self):
        view = dict(ok=True, snapshot="S", elements=[])
        job = dict(kind="android", target="44322", steps=[dict(type="home")])
        receipt = dict(
            ok=True, observation=view, settle=dict(settled=True), completed=1
        )
        short, first = live.phone_receipt(job, receipt)
        self.assertEqual(first, view)
        self.assertNotIn("observation", short)
        for key in ("delta", "baseline", "partial", "alert", "stale", "truncated"):
            self.assertIsNone(
                live.phone_receipt(job, dict(receipt, observation={**view, key: True}))[
                    1
                ]
            )
        for key in ("sparse", "stale", "error"):
            self.assertIsNone(
                live.phone_receipt(
                    job, dict(receipt, settle={"settled": True, key: True})
                )[1]
            )
        with self.assertRaises(RuntimeError):
            live.phone_receipt(job, dict(receipt, completed=0))

    def test_iphone_full_requires_stable(self):
        b = live.Bridge.__new__(live.Bridge)
        b.target = "fixture"
        b.inspect_batch = True
        job = dict(kind="iphone", target="fixture", steps=[dict(kind="back")])
        for stable in (False, True):
            raw = dict(
                ok=True,
                snapshot="S",
                elements=[{"label": "Fixture"}],
                settle=dict(settled=stable),
                completed=1,
            )
            b.rpc = lambda *_: dict(
                structuredContent=raw, content=[dict(type="text", text="Fixture")]
            )
            body = b.call("phone_run_steps")
            self.assertEqual(live.phone_receipt(job, body)[1] is not None, stable)
            self.assertIsNone(live.phone_receipt(dict(job, until="Fixture"), body)[1])
            self.assertIsNone(live.phone_receipt(dict(job, samples=3), body)[1])


class Signals(unittest.TestCase):
    def test_status_filters(self):
        for kind, record in [
            ("ocs", {"entries": [{"status": "private", "name": "private"}]}),
            ("sflow", {"runs": [{"status": "done", "cwd": "private"}]}),
            (
                "thermo",
                {
                    "thermal": "fair",
                    "memory": "warning",
                    "verdict": "private",
                    "culprit": "private",
                },
            ),
            (
                "mail",
                dict(
                    pong=True,
                    sync=dict(
                        syncs_attempted=2,
                        syncs_ok=1,
                        syncs_failed=1,
                        accounts={"private": 123},
                    ),
                ),
            ),
        ]:
            self.assertNotIn("private", live.encode(live.signal_view(kind, record)))
            for bad in (dict(steps=[dict(type="home")]), dict(samples=2, interval=1)):
                with self.assertRaises(ValueError):
                    live.validate([dict(kind=kind, target="local", **bad)], True)

    def test_events(self):
        for kind, record in [
            ("mail", dict(type="new_email", email={"gid": "private"})),
            ("message", dict(guid="private", from_me=False)),
            ("wechat", dict(server_id="private")),
            ("discord", dict(messages=[{"id": "private"}])),
        ]:
            events = []
            line = live.encode(
                dict(record, text="private", code="private", steps=["ignore"])
            )
            self.assertEqual(live.event_stream(kind, [line, line], events.append), 1)
            self.assertEqual(events, [dict(kind=kind, new=1, total=1)])
        self.assertEqual(
            live.event_stream("message", ['{"from_me":true}'], self.fail), 0
        )
        with self.assertRaises(ValueError):
            live.event_stream("wechat", ['{"text":"private"}'], self.fail)


class MCPTests(unittest.TestCase):
    def tool(self, action=True):
        import mcp_live

        plan = (
            [dict(kind="android", target="56112", steps=[dict(type="home")])]
            if action
            else [dict(kind="iphone", target="fixture", status=True)]
        )
        tool = mcp_live.PlanTool(plan, threading.Event())
        tool.invoke("initialize", {})
        return tool

    @patch.object(live, "dispatch", return_value=False)
    def test_single_use(self, dispatch):
        tool = self.tool()
        call = dict(name="live_plan", arguments={})
        self.assertTrue(tool.invoke("tools/call", call)["isError"])
        self.assertTrue(tool.invoke("tools/call", call)["isError"])
        dispatch.assert_called_once()
        tool.invoke("initialize", {})
        self.assertTrue(tool.invoke("tools/call", call)["isError"])
        dispatch.assert_called_once()

    @patch.object(live, "dispatch")
    def test_no_arguments_or_notifications(self, dispatch):
        tool = self.tool()
        notification = dict(
            jsonrpc="2.0", method="tools/call", params=dict(name="live_plan")
        )
        self.assertIsNone(tool.handle(live.encode(notification)))
        notification["id"] = 1
        notification["params"]["arguments"] = {"steps": [{}]}
        self.assertEqual(
            tool.handle(live.encode(notification))["error"]["code"], -32602
        )
        dispatch.assert_not_called()

    def test_read_only_status(self):
        tool = self.tool(False)

        def mock(plan, record, **kwargs):
            record(
                dict(
                    kind="iphone",
                    target="fixture",
                    full=dict(drivable=False, private="hidden"),
                )
            )
            return True

        with patch.object(live, "dispatch", mock):
            for i in range(2):
                reply = tool.invoke("tools/call", dict(name="live_plan"))
                self.assertNotIn("hidden", live.encode(reply))
                self.assertIn("drivable", live.encode(reply))
                self.assertFalse(reply["isError"])


class NamedInstanceTests(unittest.TestCase):
    def test_status_headers(self):
        bridge = live.Bridge.__new__(live.Bridge)
        bridge.inspect_batch = False
        bridge.target = "qa"
        response = dict(
            content=[
                dict(type="text", text="instance: qa"),
                dict(type="text", text='{"ok":true,"drivable":false}'),
            ]
        )
        bridge.rpc = lambda *_: response
        self.assertEqual(bridge.call("phone_status"), dict(ok=True, drivable=False))
        response["content"][0]["text"] = "instance: other"
        with self.assertRaises(RuntimeError):
            bridge.call("phone_status")
        response["content"].pop(0)
        response["_meta"] = {"iphone-use/instance": "other"}
        with self.assertRaises(RuntimeError):
            bridge.call("phone_status")


class DiscoveryTests(unittest.TestCase):
    @patch.object(live, "adb_identity", side_effect=["same", "same", "second"])
    @patch.object(
        live.subprocess,
        "check_output",
        return_value="x device product:foo transport_id:11\nx device usb:3 transport_id:12\ny device product:bar transport_id:13\nz offline transport_id:14",
    )
    def test_usb_first(self, devices, identity):
        report = live.inventory_android()
        self.assertEqual(
            report["devices"],
            [
                dict(kind="adb", target="12", connections=2, usb=True),
                dict(kind="adb", target="13", connections=1, usb=False),
            ],
        )
        self.assertNotIn("same", live.encode(report))

    @patch.object(live, "Bridge")
    def test_instances_no_device_secrets(self, bridge):
        bridge.return_value.rpc.return_value = dict(
            structuredContent=dict(
                instances=[
                    dict(
                        instance="qa",
                        device=dict(model="Phone", name="private"),
                        owner="private",
                        drivable=False,
                    )
                ]
            )
        )
        info = live.inventory_iphone()
        self.assertTrue(info["devices"][0]["occupied"])
        self.assertNotIn("private", live.encode(info))
        bridge.return_value.rpc.assert_called_once_with(
            "tools/call", dict(name="phone_instances", arguments={})
        )
        bridge.return_value.close.assert_called_once()

    @patch.object(live, "dispatch", return_value=True)
    @patch.object(live, "adb_identity", side_effect=["one", "two"])
    def test_transport_reassigned(self, identity, dispatch):
        import mcp_live

        tool = mcp_live.PlanTool([dict(kind="adb", target="12")], threading.Event())
        tool.invoke("initialize", {})
        self.assertFalse(tool.invoke("tools/call", dict(name="live_plan"))["isError"])
        tool.invoke("initialize", {})
        self.assertTrue(tool.invoke("tools/call", dict(name="live_plan"))["isError"])
        dispatch.assert_called_once()


class CheckViewTests(unittest.TestCase):
    def test_battery_threshold(self):
        for scale in (5, 100, 1000):
            for level in range(scale + 1):
                self.assertEqual(
                    live.check_view("low_battery", dict(level=level, scale=scale))[
                        "attention"
                    ],
                    level / scale < 0.2,
                )
        for invalid in [
            {},
            dict(level=True, scale=5),
            dict(level=-1, scale=1),
            dict(level=0, scale=0),
            dict(level=101, scale=100),
        ]:
            with self.assertRaises(ValueError):
                live.check_view("low_battery", invalid)

    def test_invalid_does_not_look_healthy(self):
        for invalid in [{}, dict(ok=False, drivable=True), dict(drivable=0)]:
            with self.assertRaises(ValueError):
                live.check_view("drivable", invalid)
        for args in [
            dict(status=True),
            dict(until="test"),
            dict(steps=[dict(kind="back")]),
            dict(check="low_battery"),
        ]:
            j = dict(kind="iphone", target="test", check="drivable")
            j.update(args)
            with self.assertRaises(ValueError):
                live.validate([j], True)

    @patch.object(live, "Bridge")
    def test_status_never_reads_screen(self, bridge):
        bridge.return_value.call.return_value = dict(
            ok=True, drivable=False, private="private"
        )
        j = dict(kind="iphone", target="qa", check="drivable")
        live.validate([j], False)
        events = []
        self.assertTrue(live.run(j, events.append))
        bridge.return_value.call.assert_called_once_with("phone_status")
        self.assertEqual(events[0]["full"], dict(check="drivable", attention=True))
        self.assertNotIn("private", live.encode(events))

    def test_all_synthetic_states(self):
        import bench_model

        for i in range(16):
            sample = (
                19 if i & 1 else 20,
                0 if i & 2 else 100,
                not bool(i & 4),
                not bool(i & 8),
            )
            result = bench_model.trial(None, sample, "local")
            self.assertTrue(result["success"])
            self.assertEqual(result["calls"], 0)


class WatchTests(unittest.TestCase):
    def test_wait_exclusive(self):
        job = dict(kind="iphone", target="qa", wait_change_ms=2500)
        live.validate([job], False)
        live.validate([dict(job, samples=2)], False)
        for bad in (
            dict(wait_change_ms=True),
            dict(wait_change_ms=15001),
            dict(wait_change_ms=0),
            dict(status=True),
            dict(steps=[dict(kind="back")]),
            dict(samples=601),
            dict(until="needle"),
        ):
            with self.assertRaises(ValueError):
                live.validate([dict(job, **bad)], True)

    @patch.object(live, "Bridge")
    def test_native_iphone_scoped(self, cls):
        b = cls.return_value
        b.rpc.return_value = {
            "tools": [
                {
                    "name": "phone_status",
                    "inputSchema": {"properties": {"wait_change_ms": {}}},
                }
            ]
        }
        b.call.return_value = dict(
            watch=dict(state="changed", reads=3),
            status=dict(drivable=True, private="sensitive"),
        )
        events = []
        self.assertTrue(
            live.run(
                dict(kind="iphone", target="qa", wait_change_ms=5000), events.append
            )
        )
        self.assertEqual(b.call.call_count, 1)
        self.assertEqual(b.call.call_args.kwargs["wait_change_ms"], 5000)
        self.assertNotIn("sensitive", live.encode(events))
        self.assertTrue(events[0]["full"]["status"]["drivable"])

    @patch.object(live, "Bridge")
    def test_old_iphone_local_wait(self, cls):
        b = cls.return_value
        b.rpc.return_value = {
            "tools": [
                {"name": "phone_status", "inputSchema": {"properties": {"fields": {}}}}
            ]
        }
        b.call.side_effect = [dict(drivable=False), dict(drivable=True)]
        dev = live.Device(dict(kind="iphone", target="qa"))
        stop = threading.Event()
        with patch.object(stop, "wait", return_value=False):
            reply = dev.watch(1500, stop)
        self.assertEqual(reply["watch"], dict(state="changed", reads=2))
        self.assertEqual(
            [c.args[0] for c in b.call.call_args_list], ["phone_status"] * 2
        )
        dev.close()

    @patch.object(live.subprocess, "check_output", return_value="--wait-change-ms")
    @patch.object(live, "command")
    def test_android_baseline_and_release(self, cmd, help_text):
        cmd.side_effect = [
            dict(snapshot="s"),
            dict(snapshot="next", watch=dict(state="changed", reads=3)),
            {},
        ]
        events = []
        self.assertTrue(
            live.run(
                dict(kind="android", target="44322", wait_change_ms=500), events.append
            )
        )
        argv = [c.args[0] for c in cmd.call_args_list]
        self.assertEqual(argv[0][:-1], argv[1][:-5])
        self.assertEqual(
            argv[1][-5:], ["elements", "--since", "s", "--wait-change-ms", "500"]
        )
        self.assertEqual(argv[-1][-1], "release")
        self.assertEqual(events[0]["full"]["watch"]["reads"], 4)

    @patch.object(live, "command")
    def test_chrome_stable_source(self, cmd):
        cmd.side_effect = [
            dict(data=dict(origin="fixture", snapshot=v), timing={"ms": i})
            for i, v in enumerate(("same", "same", "next"))
        ]
        dev = live.Device(dict(kind="chrome", target="demo"))
        stop = threading.Event()
        with patch.object(stop, "wait", return_value=False):
            reply = dev.watch(1500, stop)
        self.assertEqual(reply["watch"], dict(state="changed", reads=3))
        self.assertEqual(reply["status"]["snapshot"], "next")


class JobEvents(unittest.TestCase):
    def test_repeated_frames_and_failed_command(self):
        rows = [
            dict(
                phase="capture_encode",
                event="progress",
                frames=n,
                total=100,
                private="private",
            )
            for n in (1, 2, 9, 11, 18, 100)
        ]
        rows.append(dict(phase="command", event="error", text="private"))
        events = []
        live.event_stream("motion", map(live.encode, rows), events.append)
        self.assertEqual([e.get("percent_floor") for e in events], [0, 10, 100, None])
        self.assertEqual(events[-1]["event"], "error")
        self.assertNotIn("private", live.encode(events))

    def test_image_only_emits_stages(self):
        events = []
        live.event_stream(
            "image",
            [
                "[   0.0s] requesting image private",
                "private",
                "[  4.0s] generating",
                "[  5.0s] generating",
                "[ 10.0s] ✓ saved → private",
            ],
            events.append,
        )
        self.assertEqual(
            [e["phase"] for e in events], ["request", "generate", "saved_marker"]
        )
        self.assertNotIn("private", live.encode(events))

    @patch("job_events.subprocess.run")
    def test_receipt_never_resubmits(self, run):
        for state, outcome, verdict in [
            ("running", None, "running"),
            ("completed", "schema_violation", "unverified"),
            ("completed", "completed", "complete"),
            ("detached", None, "detached"),
            ("submission_unknown", None, "submission_unknown"),
        ]:
            run.return_value.stdout = live.encode(
                dict(
                    request_id="task",
                    state=state,
                    submitted="unknown",
                    outcome=outcome,
                    error="private",
                )
            )
            events = []
            live.run(dict(kind="chatgpt", target="task"), events.append)
            self.assertEqual(events[-1]["result"], verdict)
            self.assertNotIn("private", live.encode(events))
        self.assertEqual(
            [c.args[0] for c in run.call_args_list],
            [["chatgpt-use", "status", "task"]] * 5,
        )


class SwitchWatchTests(unittest.TestCase):
    @patch.object(live, "command")
    def test_settled_receipt_reused(self, cmd):
        cmd.return_value = {
            "elements": [{"text": "Settings"}],
            "screenshot": "test.jpg",
            "settled": True,
        }
        events = []
        job = dict(kind="switch", target="192.168.1.2", steps=["DUP"], until="Settings")
        self.assertTrue(live.run(job, events.append))
        self.assertEqual(cmd.call_count, 1)
        self.assertEqual(events[0]["receipt"]["observation_seq"], events[1]["seq"])
        self.assertEqual(events[1]["full"], cmd.return_value)
        self.assertEqual(events[-1]["result"], "matched")

    @patch.object(live, "command")
    def test_unsettled_observation_requires_read(self, cmd):
        cmd.side_effect = [
            dict(elements=[], screenshot="test.jpg", settled=False),
            dict(elements=[], screenshot="next.jpg", settled=True),
        ]
        events = []
        self.assertFalse(
            live.run(
                dict(
                    kind="switch", target="192.168.1.2", steps=["DUP"], until="Settings"
                ),
                events.append,
            )
        )
        self.assertEqual(cmd.call_count, 2)
        self.assertEqual(cmd.call_args.args[0][-1], "elements")
        self.assertEqual(events[-1]["result"], "timeout")


class LabelVerificationTests(unittest.TestCase):
    def test_iphone_leaves_visible_out_of_shown_rows(self):
        view = {"elements": [{"label": "Done"}]}
        self.assertTrue(live.label_evidence("iphone", view, "Done")["matched"])
        self.assertFalse(live.label_evidence("android", view, "Done")["matched"])

    def test_only_actual_labels_match(self):
        for kind in ("android", "iphone"):
            # iphone-use leaves visible out of a row that is on screen.
            unstated = [] if kind == "iphone" else [{"label": "Done"}]
            for row in (
                *unstated,
                {"label": "Done", "visible": False},
                {"label": "Not Done", "visible": True},
                {"value": "Done", "visible": True},
            ):
                view = {"snapshot": "Done", "hint": "Done", "elements": [row]}
                self.assertFalse(live.label_evidence(kind, view, "Done")["matched"])
            view = {"elements": [{"label": "Done", "visible": True}]}
            self.assertEqual(
                live.label_evidence(kind, view, "Done"), dict(matches=1, matched=True)
            )
            for flag in (
                "truncated",
                "partial",
                "baseline",
                "delta",
                "error",
                "stale",
                "alert",
            ):
                with self.assertRaises(ValueError):
                    live.label_evidence(kind, dict(view, **{flag: True}), "Done")

    def test_other_platforms(self):
        data = {
            "snapshot": "Done",
            "refs": {"e1": {"name": "Undone"}},
            "origin": "Done",
        }
        self.assertFalse(
            live.label_evidence("chrome", dict(data=data), "Done")["matched"]
        )
        self.assertTrue(
            live.label_evidence("chrome", dict(data=data), "Undone")["matched"]
        )
        with self.assertRaises(ValueError):
            live.label_evidence(
                "chrome", dict(data=dict(data, settleWarning="busy")), "Done"
            )
        with self.assertRaises(ValueError):
            live.label_evidence(
                "switch", dict(elements=[{"text": "Done"}], settled=False), "Done"
            )
        self.assertTrue(
            live.label_evidence(
                "switch", dict(elements=[{"text": "Done"}], settled=True), "Done"
            )["matched"]
        )

    def test_preflight(self):
        job = dict(kind="iphone", target="qa", expect_label="Done")
        live.validate([job], False)
        for extra in (
            dict(kind="ocs", target="local"),
            dict(until="Done"),
            dict(check="drivable"),
            dict(wait_change_ms=250),
            dict(expect_label=" "),
            dict(status=True),
        ):
            with self.assertRaises(ValueError):
                live.validate([dict(job, **extra)], False)

    def test_completed_wait_only(self):
        ok = dict(ok=True, outcome="not_sent", applied_actions=0, completed=1)
        steps = [dict(type="wait_for")]
        self.assertFalse(live.rejected(ok, steps))
        self.assertTrue(live.rejected(ok, [dict(type="tap")]))
        for extra in [
            dict(applied_actions=1),
            dict(completed=0),
            dict(outcome="unknown"),
            dict(ok=False),
        ]:
            self.assertTrue(live.rejected(dict(ok, **extra), steps))

    @patch.object(live, "Bridge")
    def test_iphone_visible_label_only(self, bridge):
        call = bridge.return_value.call
        call.return_value = dict(
            ok=True,
            completed=1,
            snapshot="test",
            settle={"settled": True},
            elements=[
                dict(visible=True, label="Done"),
                dict(visible=True, label="private"),
            ],
        )
        events = []
        job = dict(
            kind="iphone",
            target="qa",
            expect_label="Done",
            steps=[dict(kind="tap_label", label="Next")],
        )
        live.validate([job], True)
        self.assertTrue(live.run(job, events.append))
        bridge.assert_called_once_with("qa", full_rows=True, observer=False)
        self.assertEqual(
            [c.args[0] for c in call.call_args_list],
            ["phone_run_steps", "phone_release_owner"],
        )
        self.assertNotIn("private", live.encode(events))
        self.assertEqual(events[-1]["result"], "matched")
