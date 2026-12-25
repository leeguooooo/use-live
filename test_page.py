import json
import subprocess
import threading
import unittest
from unittest.mock import Mock, patch
import use_live as live
from live_page import Page


def reply(code=0, **body):
    return subprocess.CompletedProcess([], code, json.dumps(body), "")


TIMEOUT = reply(1, success=False, error="Wait timed out after 200ms\nHint: none")
SEEN = reply(0, success=True, data=dict(result=True))


class Chrome:
    """Answers the chrome-use command line. Each text is one state of the page."""

    def __init__(self, *texts, waits=()):
        self.texts = list(texts)
        self.waits = list(waits)
        self.calls = []

    def __call__(self, args, **kwargs):
        self.calls.append(args)
        verb = args[4]
        if verb == "wait":
            row = self.waits.pop(0) if self.waits else TIMEOUT
            if isinstance(row, Exception):
                raise row
            return row
        if verb == "eval":
            text = self.texts.pop(0) if len(self.texts) > 1 else self.texts[0]
            return reply(success=True, data=dict(result=json.dumps(["v" + text, text])))
        return reply(success=True, data=dict(origin="fixture", snapshot="- button"))


class Never(threading.Event):
    def wait(self, timeout=None):
        return self.is_set()


def watch(chrome, stop=None, **job):
    events = []
    plan = dict(kind="chrome", target="qa", samples=2, wait_change_ms=1, **job)
    live.validate([plan], False)
    with patch.object(subprocess, "run", side_effect=chrome):
        live.run(plan, events.append, stop=stop or Never())
    return events


class PageTests(unittest.TestCase):
    def test_first_change_follows_a_baseline(self):
        rows = watch(Chrome("Waiting", "Paid", waits=[SEEN]))
        self.assertEqual(rows[0]["seq"], 1)
        self.assertEqual(rows[0]["full"]["text"], "Waiting")
        # The snapshot is identical, so only the plain text shows the change.
        self.assertEqual(rows[1]["seq"], 2)
        self.assertIn("Paid", live.encode(rows[1]))

    def test_quiet_page_is_not_a_failure(self):
        rows = watch(Chrome("Waiting"))
        self.assertEqual([r.get("seq") for r in rows], [1, None])
        self.assertEqual(rows[-1]["result"], "complete")

    def test_text_gone_ends_the_watch(self):
        chrome = Chrome("Waiting 9", "Paid", waits=[SEEN, SEEN, SEEN])
        rows = watch(chrome, until_gone="Waiting")
        self.assertEqual(rows[-1]["result"], "matched")

    def test_text_that_only_flickers_is_not_gone(self):
        rows = watch(Chrome("Waiting", waits=[SEEN, SEEN, TIMEOUT]), until_gone="Waiting")
        self.assertEqual(rows[-1]["result"], "timeout")
        self.assertEqual([r["seq"] for r in rows if "seq" in r], [1])

    def test_absent_text_cannot_be_gone(self):
        rows = watch(Chrome("Paid"), until_gone="Wating")
        self.assertEqual(rows[-2]["error"], "LookupError")
        self.assertEqual(rows[-1]["result"], "failed")

    def test_until_ignores_other_changes(self):
        rows = watch(Chrome("Waiting 1", "Waiting 2"), until="Paid")
        self.assertEqual([r["seq"] for r in rows if "seq" in r], [1])
        self.assertEqual(rows[-1]["result"], "timeout")

    def test_one_lost_read_is_repeated_and_a_dead_tab_fails(self):
        lost = reply(1, success=False, error="CDP error")
        rows = watch(Chrome("Waiting", "Paid", waits=[lost, SEEN]))
        self.assertEqual(rows[-1]["result"], "complete")
        self.assertEqual(rows[1]["seq"], 2)
        rows = watch(Chrome("Waiting", waits=[lost, lost, lost]))
        self.assertEqual(rows[-1]["result"], "failed")

    def test_waits_stay_below_the_browser_limit(self):
        chrome = Chrome("Waiting", waits=[SEEN])
        page = Page(["chrome-use", "--session", "qa", "--json"], Mock())
        page.snapshot.return_value = dict(data=dict(origin="", snapshot=""))
        with patch.object(subprocess, "run", side_effect=chrome):
            page.follow(15000, Never(), dict(page="old"))
        self.assertEqual(chrome.calls[0][-1], "1500")

    def test_stopped_before_the_next_wait(self):
        stop = Never()
        chrome = Chrome("Waiting")
        real = chrome.__call__

        def once(args, **kwargs):
            if args[4] == "snapshot":
                stop.set()
            return real(args, **kwargs)

        rows = watch(once, stop=stop)
        self.assertEqual(rows[-2]["error"], "InterruptedError")
        self.assertFalse([c for c in chrome.calls if c[4] == "wait"])

    def test_polling_until_reads_plain_text(self):
        events = []
        with patch.object(subprocess, "run", side_effect=Chrome("Status: Paid")):
            live.run(dict(kind="chrome", target="qa", until="Paid"), events.append)
        self.assertEqual(events[-1]["result"], "matched")

    def test_validation(self):
        base = dict(kind="chrome", target="qa", samples=2, wait_change_ms=500)
        live.validate([dict(base, until_gone="Waiting")], False)
        for bad in (
            dict(base, until_gone=" "),
            dict(base, until_gone="a", until="b"),
            dict(base, until_gone="a", samples=1),
            dict(base, until_gone="a", kind="iphone"),
            dict(kind="chrome", target="qa", samples=2, until_gone="a"),
        ):
            with self.assertRaises(ValueError):
                live.validate([bad], False)


if __name__ == "__main__":
    unittest.main()
