import threading
import time
import unittest
from unittest.mock import patch
import family
from live_stream import Stream
from live_wake import Ocs, Waker
from mcp_jobs import Jobs, RequestError
from use_live import encode


class Page:
    """A fake page per target. Tests change the text while a watch runs."""

    text = {}
    gate = None

    def __init__(self, job):
        self.job = job

    def request(self, steps=None, status=False):
        if self.gate:
            self.gate.wait(2)
        return dict(ok=True, page=self.text.get(self.job["target"], "PRIVATE_TEXT"))

    def close(self):
        pass


def watch(target, **more):
    return dict(kind="chrome", target=target, samples=600, interval=0.2, **more)


def until(check, seconds=3):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.01)
    return False


class Case(unittest.TestCase):
    def setUp(self):
        Page.text = {}
        Page.gate = None
        self.woken = []


class AddTests(Case):
    def test_add_while_another_job_runs(self):
        events = []
        with Stream(
            {"one": watch("duplex-a")}, False, events.append, Page, addable=True
        ) as s:
            s.command(dict(op="run", job="one", id="r1"))
            s.command(dict(op="add", job="two", spec=dict(kind="chrome", target="duplex-b")))
            s.command(dict(op="add", job="same", spec=dict(kind="chrome", target="duplex-a")))
            s.command(dict(op="run", job="two", id="r2"))
            self.assertTrue(
                until(lambda: any(e["event"] == "done" and e["id"] == "r2" for e in events))
            )
            self.assertIsNotNone(s.lanes[("chrome", "duplex-a")].active)
            self.assertEqual(len(s.lanes), 2)
            s.command(dict(op="cancel", job="one"))
            self.assertTrue(s.wait(2))

    def test_add_needs_opt_in_and_action_consent(self):
        spec = dict(kind="chrome", target="duplex-c")
        act = dict(spec, steps=[["click", "@e1"]])
        with Stream({"one": watch("duplex-a")}, False, lambda _: None, Page) as s:
            with self.assertRaises(ValueError):
                s.command(dict(op="add", job="two", spec=spec))
        with Stream({}, False, lambda _: None, Page, addable=True) as s:
            with self.assertRaises(ValueError):
                s.command(dict(op="add", job="act", spec=act))
            self.assertFalse(s.lanes)
        with Stream(
            {"one": watch("duplex-a")}, True, lambda _: None, Page, addable=True
        ) as s:
            with self.assertRaises(ValueError):
                s.command(dict(op="add", job="act", spec=dict(act, target="duplex-a")))
            s.command(dict(op="add", job="act", spec=act))
            self.assertTrue(s.controllers[("chrome", "duplex-c")])

    def test_added_device_is_locked_and_released(self):
        spec = dict(kind="chrome", target="duplex-lock")
        with Stream({}, False, lambda _: None, Page, addable=True) as a:
            a.command(dict(op="add", job="x", spec=spec))
            with Stream({}, False, lambda _: None, Page, addable=True) as b:
                with self.assertRaises(ValueError):
                    b.command(dict(op="add", job="x", spec=spec))
                self.assertFalse(b.lanes)
        with Stream({"x": spec}, False, lambda _: None, Page):
            pass


class WakeTests(Case):
    def waker(self, **options):
        w = Waker(self.woken.append, **dict(dict(delay=0.05, gap=5), **options))
        self.addCleanup(w.close, False)
        return w

    def data(self, seq, ident="r"):
        return dict(event="data", id=ident, job="j", data=dict(seq=seq, full="PRIVATE_TEXT"))

    def test_busy_page_wakes_once_per_gap(self):
        w = self.waker()
        w.event(self.data(1))
        for n in range(2, 60):
            w.event(self.data(n))
            time.sleep(0.005)
        time.sleep(0.2)
        self.assertEqual([r["state"] for r in self.woken], ["changed"])
        self.assertNotIn("PRIVATE_TEXT", encode(self.woken))
        w.event(dict(event="done", id="r", job="j", result="matched"))
        self.assertTrue(until(lambda: len(self.woken) == 2, 1))
        time.sleep(0.1)
        self.assertEqual([r["state"] for r in self.woken], ["changed", "matched"])

    def test_a_page_that_never_rests_wakes_less_and_less(self):
        w = self.waker(delay=0, gap=0.05, slowest=0.4)
        end = time.monotonic() + 1.5
        n = 1
        while time.monotonic() < end:
            n += 1
            w.event(self.data(n))
            time.sleep(0.005)
        # A fixed gap would have woken about 30 times.
        self.assertLessEqual(len(self.woken), 8)
        self.assertGreaterEqual(len(self.woken), 4)
        w.event(dict(event="done", id="r", job="j", result="matched"))
        self.assertTrue(until(lambda: self.woken[-1]["state"] == "matched", 0.2))

    def test_first_frame_and_cancelled_job_stay_quiet(self):
        w = self.waker()
        w.event(self.data(1))
        w.event(self.data(2, "old"))
        w.event(dict(event="done", id="old", job="j", result="cancelled"))
        time.sleep(0.2)
        self.assertEqual(self.woken, [])

    def test_uncertain_delivery_is_reported_not_resent(self):
        calls, failed = [], []

        def sink(row):
            calls.append(row)
            raise TimeoutError()

        w = Waker(sink, lambda row, state: failed.append(state), delay=0)
        w.event(dict(event="done", id="r", job="j", result="failed"))
        w.close()
        self.assertEqual((len(calls), failed), (1, ["unknown"]))

    @patch("live_wake.subprocess.run")
    def test_receiver_is_fixed_and_text_is_minimal(self, run):
        run.return_value.returncode = 0
        Ocs("agent-1")(dict(job="pay", state="matched", id="r_0", to="other", page="PRIVATE_TEXT"))
        argv = run.call_args.args[0]
        self.assertEqual(argv[:3], ["ocs", "dm", "agent-1"])
        self.assertNotIn("PRIVATE_TEXT", " ".join(argv))
        self.assertNotIn("other", argv)
        for bad in ("--as", "", "a b", None):
            with self.assertRaises(ValueError):
                Ocs(bad)


class ClientTests(Case):
    def jobs(self, catalog=None, **options):
        j = Jobs(
            catalog or {}, factory=Page, addable=True, wake=self.woken.append, **options
        )
        self.addCleanup(j.shutdown)
        return j

    def test_page_change_wakes_without_polling(self):
        Page.text["duplex-pay"] = "waiting"
        j = self.jobs()
        j.call("live_add", dict(job="pay", until="paid", **watch("duplex-pay")))
        j.call("live_run", dict(run_id="r", jobs=["pay"], wait_ms=0))
        time.sleep(0.3)
        self.assertEqual(self.woken, [])
        Page.text["duplex-pay"] = "paid"
        self.assertTrue(until(lambda: self.woken))
        self.assertEqual(self.woken[0]["state"], "matched")
        self.assertEqual(self.woken[0]["id"], "r_0")

    def test_server_refuses_added_actions(self):
        for execute in (False, True):
            j = self.jobs(execute=execute)
            for extra in (
                dict(steps=[["click", "@e1"]]),
                dict(steps=[]),
                dict(wake="other"),
            ):
                with self.assertRaises(RequestError) as err:
                    j.call("live_add", dict(job="x", kind="chrome", target="duplex-x", **extra))
                self.assertEqual(err.exception.code, "watch_only")
            self.assertFalse(j.catalog)
        closed = Jobs({"one": watch("duplex-a")}, factory=Page)
        self.addCleanup(closed.shutdown)
        with self.assertRaises(RequestError):
            family.Family(jobs=closed).call(
                "live_add", dict(job="x", kind="chrome", target="duplex-x")
            )

    def test_change_of_mind_replaces_only_that_device(self):
        j = self.jobs({"shop": watch("duplex-s"), "other": watch("duplex-o")})
        j.call("live_run", dict(run_id="old", jobs=["shop", "other"], wait_ms=0))
        j.call("live_add", dict(job="new", kind="chrome", target="duplex-s"))
        with self.assertRaises(RequestError) as err:
            j.call("live_run", dict(run_id="busy", jobs=["new"]))
        self.assertEqual(err.exception.code, "busy")
        r = j.call("live_replace", dict(run_id="new1", job="new", wait_ms=1500))
        self.assertEqual(r["jobs"][0]["state"], "complete")

        def states():
            rows = j.call("live_status", dict(run_id="old"))["jobs"]
            return {x["job"]: x["state"] for x in rows}

        # The other device's thread may not have started yet on a busy machine.
        self.assertTrue(
            until(lambda: states() == {"shop": "cancelled", "other": "started"}),
            states(),
        )
        self.assertTrue(until(lambda: self.woken))
        self.assertEqual({w["id"] for w in self.woken}, {"new1_0"})

    def test_replace_refused_after_action_was_sent(self):
        Page.gate = threading.Event()
        cat = {
            "act": dict(kind="chrome", target="duplex-act", steps=[["click", "@e1"]]),
            "look": dict(kind="chrome", target="duplex-act"),
        }

        class Clicker(Page):
            def act_and_read(self, steps):
                self.gate.wait(2)
                return dict(ok=True), dict(ok=True)

        j = Jobs(cat, True, factory=Clicker)
        self.addCleanup(j.shutdown)
        self.addCleanup(Page.gate.set)
        j.call("live_run", dict(run_id="a", jobs=["act"], wait_ms=0))
        lane = j.engine.lanes[("chrome", "duplex-act")]
        self.assertTrue(until(lambda: lane.active and lane.active.issued))
        with self.assertRaises(RequestError) as err:
            j.call("live_replace", dict(run_id="b", job="look"))
        self.assertEqual(err.exception.code, "in_flight")
        self.assertTrue(j.call("live_pause", dict(job="look"))["action_already_sent"])

    def test_pause_and_resume(self):
        j = self.jobs({"shop": watch("duplex-s")})
        j.call("live_run", dict(run_id="a", jobs=["shop"], wait_ms=0))
        self.assertTrue(j.call("live_pause", dict(job="shop"))["paused"])
        with self.assertRaises(RequestError) as err:
            j.call("live_run", dict(run_id="b", jobs=["shop"]))
        self.assertEqual(err.exception.code, "paused")
        back = j.call("live_resume", dict(job="shop"))
        self.assertEqual((back["paused"], back["continued"]), (False, "shop"))
        with self.assertRaises(RequestError) as err:
            j.call("live_run", dict(run_id="c", jobs=["shop"]))
        self.assertEqual(err.exception.code, "busy")
        # The stopped attempt must not close the row of the continued one.
        lane = j.engine.lanes[("chrome", "duplex-s")]
        self.assertTrue(until(lambda: lane.active and not lane.queue))
        row = j.call("live_status", dict(run_id="a"))["jobs"][0]
        self.assertEqual((row["state"], row["finished"]), ("started", False))
        j.call("live_cancel", dict(run_id="a"))
        self.assertTrue(j.engine.wait(3))
        row = j.call("live_status", dict(run_id="a"))["jobs"][0]
        self.assertEqual((row["state"], row["finished"]), ("cancelled", True))
        self.assertNotIn("continued", j.call("live_resume", dict(job="shop")))

    def test_resume_never_repeats_an_action(self):
        act = dict(kind="chrome", target="duplex-act", steps=[["click", "@e1"]])
        sent = []

        class Clicker(Page):
            def act_and_read(self, steps):
                sent.append(steps)
                Page.gate.wait(2)
                return dict(ok=True), dict(ok=True)

        Page.gate = threading.Event()
        self.addCleanup(Page.gate.set)
        j = Jobs({"act": act}, True, factory=Clicker)
        self.addCleanup(j.shutdown)
        j.call("live_run", dict(run_id="a", jobs=["act"], wait_ms=0))
        self.assertTrue(until(lambda: sent))
        j.call("live_pause", dict(job="act"))
        Page.gate.set()
        self.assertTrue(until(lambda: not j.engine.lanes[("chrome", "duplex-act")].active))
        try:
            self.assertNotIn("continued", j.call("live_resume", dict(job="act")))
        except RequestError as err:
            self.assertEqual(err.code, "uncertain")
        self.assertEqual(len(sent), 1)

    def test_added_watch_survives_release(self):
        j = self.jobs()
        j.call("live_add", dict(job="x", kind="chrome", target="duplex-x"))
        j.call("live_run", dict(run_id="a", jobs=["x"], wait_ms=1000))
        j.call("live_release", {})
        self.assertTrue(
            j.call("live_run", dict(run_id="b", jobs=["x"], wait_ms=1000))["finished"]
        )


if __name__ == "__main__":
    unittest.main()
