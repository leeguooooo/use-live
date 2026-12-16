import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from live_stream import Stream, Cadence


class Fake:
    def __init__(self, job):
        self.job = job

    def request(self, steps=None, status=False):
        return {"ok": True, "drivable": True}

    def close(self):
        pass


jobs = {
    "left": dict(kind="iphone", target="qa-left", status=True),
    "next": dict(kind="iphone", target="qa-left", status=True),
    "right": dict(kind="iphone", target="qa-right", status=True),
}


def msg(job, i, op="run"):
    return {"op": op, "id": "j" + str(i), "job": job}


class StreamTests(unittest.TestCase):
    def test_cadence(self):
        c = Cadence({"kind": "iphone", "interval": 1})
        gaps = []
        for flag in [True, False, False, False, False, False, True]:
            c.sample(flag)
            gaps.append(c.delay)
        self.assertEqual(gaps, [0.5, 1, 2, 4, 8, 8, 0.5])

    def test_replace_and_parallel(self):
        entered = threading.Event()
        finish = threading.Event()
        other = threading.Event()
        events = []

        class Slow(Fake):
            def request(self, *a, **kw):
                if self.job["target"] == "qa-left" and not entered.is_set():
                    entered.set()
                    finish.wait(2)
                else:
                    other.set()
                return dict(drivable=True)

        with Stream(jobs, False, events.append, Slow) as live:
            live.command(msg("left", 1))
            self.assertTrue(entered.wait(1))
            live.command(msg("left", 2))
            live.command(msg("right", 3))
            self.assertTrue(other.wait(1))
            live.command(msg("next", 4, "replace"))
            finish.set()
            self.assertTrue(live.wait(2))
        self.assertEqual(
            {r["id"]: r["result"] for r in events if r["event"] == "done"},
            {"j1": "cancelled", "j2": "cancelled", "j3": "complete", "j4": "complete"},
        )
        self.assertFalse(
            any(e.get("id") == "j1" and e["event"] == "data" for e in events)
        )

    def test_pause_rejects_new_and_duplicate(self):
        with Stream(jobs, False, lambda _: None, Fake) as s:
            s.command(dict(op="pause", job="left"))
            with self.assertRaises(ValueError):
                s.command(msg("next", 1))
            s.command(dict(op="resume", job="left"))
            s.command(msg("next", 1))
            with self.assertRaises(ValueError):
                s.command(msg("right", 1))
            with self.assertRaises(ValueError):
                s.command(dict(msg("left", 2), steps=[]))

    def test_lost_receipt_freezes_one_lane(self):
        hits = []

        class Lost(Fake):
            def request(self, steps=None, status=False):
                hits.append(self.job["target"])
                if steps:
                    raise TimeoutError()
                return dict(ok=True)

        plan = dict(
            jobs, left=dict(kind="iphone", target="qa-left", steps=[dict(kind="back")])
        )
        with Stream(plan, True, lambda _: None, Lost) as s:
            s.command(msg("left", 1))
            self.assertTrue(s.wait(1))
            with self.assertRaises(ValueError):
                s.command(dict(op="resume", job="left"))
            s.command(msg("right", 2))
        self.assertEqual(hits, ["qa-left", "qa-right"])

    def test_stream_before_eof(self):
        import subprocess, select

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "jobs.json"
            p.write_text(
                json.dumps(
                    {"only": {"kind": "iphone", "target": "demo", "status": True}}
                )
            )
            proc = subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).with_name("use_live.py")),
                    "--stream",
                    str(p),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            try:
                self.assertEqual(json.loads(proc.stdout.readline())["event"], "ready")
                proc.stdin.write('{"op":"pause","job":"only"}\n')
                proc.stdin.flush()
                self.assertTrue(select.select([proc.stdout], [], [], 2)[0])
                self.assertTrue(json.loads(proc.stdout.readline())["paused"])
                proc.stdin.close()
                self.assertEqual(proc.wait(2), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                proc.stdout.close()

    @patch("use_live.Bridge")
    def test_one_client_per_route(self, b):
        b.return_value.call.return_value = {"ok": True}
        with Stream(jobs, False, lambda _: None) as s:
            s.command(msg("left", 1))
            s.command(msg("next", 2))
        b.assert_called_once_with("qa-left", full_rows=True, observer=True)
        b.return_value.close.assert_called_once()

    def test_cancel_while_waiting(self):
        ready = threading.Event()
        events = []

        def output(e):
            events.append(e)
            if e["event"] == "data":
                ready.set()

        with Stream(
            {"watch": dict(kind="iphone", target="qa-watch", samples=80, interval=10)},
            False,
            output,
            Fake,
        ) as engine:
            engine.command(msg("watch", 1))
            self.assertTrue(ready.wait(1))
            engine.command(dict(op="cancel", job="watch"))
            self.assertTrue(engine.wait(1))
        self.assertEqual(events[-1]["result"], "cancelled")
        self.assertEqual(events[-1]["samples"], 1)

    def test_route_switch_rejects_observation(self):
        from unittest.mock import Mock

        with Stream(jobs, False, lambda _: None, Fake) as s:
            s.wifi = Mock()
            s.wifi.ready.side_effect = [{}, {}, RuntimeError("route changed")]
            s.command(msg("left", 1))
            self.assertTrue(s.wait(1))
            self.assertEqual(s.results, {"j1": "failed"})
