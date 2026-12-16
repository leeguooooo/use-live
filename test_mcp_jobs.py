from unittest import TestCase
from unittest.mock import patch
import threading
import json
import family
from mcp_jobs import Jobs, RequestError
from use_live import encode


class Client:
    calls = []

    def __init__(self, job):
        self.job = job

    def request(self, steps=None, status=False):
        self.calls.append(self.job["target"])
        return dict(ok=True, drivable=True, private="PRIVATE_TEXT")

    def close(self):
        pass


CAT = {
    k: dict(kind="iphone", target="fixture-private-" + k, status=True)
    for k in ["a", "b"]
}


class Tests(TestCase):
    def setUp(self):
        Client.calls = []

    def jobs(self, cat=CAT, driver=Client, execute=False):
        jobs = Jobs(cat, execute=execute, factory=driver)
        self.addCleanup(jobs.close)
        return jobs

    def test_versions(self):
        s = family.Family()
        for v in ("2024-11-05", "2025-03-26", "2025-06-18"):
            self.assertEqual(
                s.invoke("initialize", dict(protocolVersion=v))["protocolVersion"], v
            )
            r = s.invoke(
                "tools/call",
                dict(name="family_discover", arguments=dict(query="memory")),
            )
            self.assertEqual("structuredContent" in r, v == "2025-06-18")
            if "structuredContent" in r:
                self.assertEqual(
                    r["structuredContent"], json.loads(r["content"][0]["text"])
                )

    @patch("family.inventory")
    def test_discovery_cache_and_filter(self, scan):
        scan.return_value = [
            dict(
                name="phone-use",
                available=True,
                group="custom",
                summary="Phone",
                via=["cli"],
            )
        ]
        s = family.Family()
        self.assertEqual(
            s.call("family_discover", {})["tools"],
            [dict(name="phone-use", available=True)],
        )
        self.assertEqual(
            s.call("family_discover", dict(query="custom", detail=True))["tools"],
            scan.return_value,
        )
        scan.assert_called_once()
        s.call("family_discover", dict(refresh=True))
        self.assertEqual(scan.call_count, 2)

    def test_parallel_and_duplicate(self):
        j = self.jobs()
        msg = dict(run_id="qa1", jobs=["a", "b"], wait_ms=1000)
        first = j.call("live_run", msg)
        self.assertTrue(first["finished"])
        self.assertEqual(j.call("live_run", msg), first)
        self.assertEqual(j.call("live_status", dict(run_id="qa1")), first)
        self.assertEqual(len(Client.calls), 2)
        self.assertNotIn("PRIVATE_TEXT", encode(first))
        self.assertNotIn("fixture-private", encode(first))
        self.assertTrue(first["jobs"][0]["drivable"])
        with self.assertRaises(RequestError):
            j.call("live_run", dict(msg, jobs=["b"]))

    def test_invalid_batch_never_executes(self):
        j = self.jobs(dict(CAT, alias=CAT["a"]))
        for args in [
            dict(jobs=["a", "alias"]),
            dict(jobs=["a", "missing"]),
            dict(jobs=["a"], steps=[]),
            dict(jobs=["a"], wait_ms=True),
        ]:
            with self.assertRaises(ValueError):
                j.call("live_run", dict(args, run_id="r"))
        self.assertFalse(j.open)
        self.assertFalse(Client.calls)

    def test_cancel_one(self):
        entered = threading.Event()
        release = threading.Event()

        class Slow(Client):
            def request(self, *args, **kwargs):
                if self.job == CAT["a"]:
                    entered.set()
                    release.wait(2)
                return super().request(*args, **kwargs)

        j = self.jobs(driver=Slow)
        try:
            j.call("live_run", dict(run_id="a1", jobs=["a", "b"], wait_ms=0))
            self.assertTrue(entered.wait(1))
            with self.assertRaises(RequestError):
                j.call("live_release", {})
            with self.assertRaises(RequestError):
                j.call("live_run", dict(run_id="a2", jobs=["a"]))
            j.call("live_cancel", dict(run_id="a1", job="a"))
        finally:
            release.set()
        state = j.call("live_status", dict(run_id="a1", wait_ms=1000))
        self.assertEqual([r["state"] for r in state["jobs"]], ["cancelled", "complete"])

    def test_action_deny_and_freeze(self):
        cat = {
            "act": dict(
                kind="iphone", target="fixture-private-a", steps=[dict(kind="back")]
            )
        }
        with self.assertRaises(ValueError):
            Jobs(cat)

        class Lost(Client):
            def request(self, *args, **kw):
                self.calls.append("sent")
                raise TimeoutError()

        j = self.jobs(cat, Lost, True)
        msg = dict(run_id="mut", jobs=["act"], wait_ms=1000)
        r = j.call("live_run", msg)
        self.assertEqual(r["next"], "inspect_before_retry")
        j.call("live_release", {})
        j.call("live_run", msg)
        with self.assertRaises(RequestError):
            j.call("live_run", dict(msg, run_id="other"))
        self.assertEqual(Client.calls, ["sent"])

    def test_tools_and_route(self):
        s = family.Family(jobs=self.jobs())
        s.invoke("initialize", {})
        tools = s.invoke("tools/list", {})["tools"]
        self.assertTrue(
            {"live_run", "live_status", "live_cancel"} <= {t["name"] for t in tools}
        )
        r = s.call("family_route", dict(task="check iPhone"))
        self.assertEqual({j["job"] for j in r["candidate_jobs"]}, {"a", "b"})
        self.assertNotIn("fixture-private", encode(r))
        self.assertFalse(Client.calls)

    def test_release_drops_locks_preserves_identity(self):
        j = self.jobs()
        a = dict(run_id="r", jobs=["a"], wait_ms=1000)
        first = j.call("live_run", a)
        self.assertTrue(j.call("live_release", {})["released"])
        self.assertFalse(j.open)
        self.assertEqual(j.call("live_run", a), first)
        self.assertEqual(len(Client.calls), 1)
        j.call("live_run", dict(a, run_id="s"))
        self.assertEqual(len(Client.calls), 2)
