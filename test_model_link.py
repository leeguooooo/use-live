import threading
import sys
import unittest
import live_stream as stream
from model_link import Coordinator, Link

FAKE = r"""
import sys,json,time
for line in sys.stdin:
    q=json.loads(line)
    if q['id']=='broken':break
    def send(**k):print(json.dumps(dict(id=q['id'],**k)),flush=True)
    if q['id']=='slow':time.sleep(.15)
    send(event='delta',text='A' if 'Options:' in q['prompt'] else 'checked')
    send(event='delta',text='\n')
    time.sleep(.08)
    send(event='done',usage={'input':20,'output':2,'cached':0})
"""
CMD = [sys.executable, "-u", "-c", FAKE]
JOBS = {
    n: dict(kind="iphone", target="test-" + n, check="drivable") for n in ("one", "two")
}


class Client:
    def __init__(self, j):
        pass

    def request(self, **kw):
        return {"drivable": True}

    def close(self):
        pass


class TestModel(unittest.TestCase):
    def test_link_retry_only_next_request(self):
        c = Link(CMD)
        try:
            with self.assertRaises(EOFError):
                c.ask("broken", "noop")
            self.assertEqual(c.ask("new", "noop")["connection"], 2)
        finally:
            c.close()

    def test_model_control(self):
        rows = []
        ready = threading.Event()

        def output(row):
            rows.append(row)
            if row["event"] == "done" and row.get("id") == "q_2":
                ready.set()

        with stream.Stream(JOBS, False, output, Client) as s:
            c = Coordinator(s, dict(planner=CMD, judge=CMD))
            try:
                c.command(
                    dict(op="ask", id="q", options={"A": ["one", "two"]}, text="Both")
                )
                self.assertTrue(ready.wait(2))
                self.assertTrue(s.wait(2))
                c.command(dict(op="review", id="r", tasks=["q_1", "q_2"]))
                c.command(dict(op="review", id="a", tasks=["q_1"], audit=True))
                c.command(dict(op="ask", id="q2", options={"A": ["one"]}, text="one"))
            finally:
                c.close()
        self.assertLess(
            next(r["at_ms"] for r in rows if r["event"] == "started"),
            next(r["at_ms"] for r in rows if r["event"] == "model_done"),
        )
        self.assertEqual(c.totals["input"], 60)
        self.assertEqual(c.totals["output"], 6)
        self.assertEqual(c.links["planner"].starts, 1)
        self.assertEqual(c.links["judge"].starts, 1)
        self.assertTrue(any(r.get("role") == "local" for r in rows))

    def test_late_output_cannot_undo_cancellation(self):
        events = []
        with stream.Stream(JOBS, False, events.append, Client) as s:
            c = Coordinator(s, dict(planner=CMD, judge=CMD))
            try:
                c.command(
                    dict(
                        op="ask", id="slow", options={"A": ["one", "two"]}, text="both"
                    )
                )
                c.command(dict(op="cancel", job="one"))
                with self.assertRaises(ValueError):
                    c.command(
                        dict(op="ask", id="x", options={"A": ["unknown"]}, text="bad")
                    )
            finally:
                c.close()
        self.assertEqual([r["job"] for r in events if r["event"] == "started"], ["two"])

    def test_other_choice_never_sent(self):
        events = []
        with stream.Stream(JOBS, False, events.append, Client) as s:
            c = Coordinator(s, dict(planner=CMD, judge=CMD))
            try:
                c.command(dict(op="ask", id="no", options={"B": ["one"]}, text="bad"))
            finally:
                c.close()
            self.assertTrue(s.failed)
        self.assertFalse(any(e["event"] == "started" for e in events))

    def test_stop_interrupts_worker(self):
        import time

        c = Link([sys.executable, "-u", "-c", "import time;time.sleep(30)"])
        seen = []

        def read():
            try:
                c.ask("q", "check")
            except (EOFError, ValueError, BrokenPipeError):
                seen.append(True)

        t = threading.Thread(target=read)
        t.start()
        try:
            for _ in range(100):
                if c.p:
                    break
                time.sleep(0.01)
            c.abort()
            t.join(3)
            self.assertEqual(seen, [True])
        finally:
            c.close()
