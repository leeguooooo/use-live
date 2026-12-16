import base64, json, random, threading, unittest, zlib
from live_stream import Stream
from live_hub import Hub, Topic
from test_model_link import Client, JOBS, CMD
from model_link import Coordinator


class HubTests(unittest.TestCase):
    def test_incremental_pixels(self):
        topic = Topic()
        raw = bytearray(random.Random(31).randbytes(128 * 128 * 4))

        def push(n):
            return topic.push(
                dict(
                    op="push",
                    job="one",
                    seq=n,
                    epoch=1,
                    width=128,
                    height=128,
                    pixels=base64.b64encode(raw).decode(),
                )
            )

        first = push(1)
        self.assertEqual(zlib.decompress(base64.b64decode(first["rgba"])), raw)
        self.assertIsNone(push(2))
        raw[0] = raw[0] ^ 1
        delta = push(3)
        self.assertEqual(delta["base"], 1)
        self.assertEqual(delta["tiles"][0][:2], [0, 0])
        self.assertEqual(len(delta["tiles"]), 1)
        self.assertEqual(
            zlib.decompress(base64.b64decode(delta["tiles"][0][2])),
            b"".join(raw[i * 512 : i * 512 + 256] for i in range(64)),
        )
        self.assertLess(len(json.dumps(delta)), len(json.dumps(first)) * 0.3)
        self.assertEqual(push(5)["event"], "gap")
        with self.assertRaises(ValueError):
            push(4)
        topic.reset()
        with self.assertRaises(ValueError):
            push(1)

    def test_predictions_and_controls(self):
        e = []
        with Stream(JOBS, False, e.append, Client) as s:
            hub = Hub(
                s,
                None,
                dict(
                    predict=True,
                    phrases={
                        "both": dict(op="run", jobs=["one", "two"]),
                        "halt": dict(op="pause", jobs=["one"]),
                    },
                ),
            )
            for i in range(4):
                hub.command(dict(op="intent", id="i" + str(i), text="Both."))
                self.assertTrue(s.wait(2))
            self.assertTrue(
                any(r["event"] == "prediction" and not r["executed"] for r in e)
            )
            with self.assertRaises(ValueError):
                hub.command(dict(op="intent", id="i1", text="Both"))
            hub.command(dict(op="intent", id="q", text="halt"))
            with self.assertRaises(ValueError):
                hub.command(dict(op="intent", id="r", text="both"))
            self.assertEqual(len(s.seen), 8)

    def test_local_then_model(self):
        events = []
        with Stream(JOBS, False, events.append, Client) as s:
            c = Coordinator(s, dict(planner=CMD, judge=CMD))
            try:
                h = Hub(
                    s,
                    c,
                    dict(
                        phrases={"check": dict(op="run", jobs=["one"])},
                        routes={"simple": {"A": ["two"]}},
                    ),
                )
                h.command(dict(op="intent", id="a", text="check"))
                h.command(dict(op="intent", id="b", text="other", route="simple"))
            finally:
                c.close()
            self.assertTrue(s.wait(3))
            self.assertEqual(c.totals["calls"], 1)
            self.assertEqual(s.results, {"a_1": "matched", "b_1": "matched"})

    def test_input_is_data(self):
        e = []
        with Stream(JOBS, False, e.append, Client) as s:
            h = Hub(s, None, dict(feeds=["one"]))
            h.command(
                dict(
                    op="push",
                    seq=1,
                    epoch=1,
                    job="one",
                    state=dict(op="run", job="two"),
                )
            )
            self.assertFalse(s.seen)
            with self.assertRaises(KeyError):
                h.command(dict(op="push", job="two"))
            with self.assertRaises(ValueError):
                h.command(dict(op="intent", id="a", text="go", final=False))

    def test_speech_interrupt(self):
        waiting = threading.Event()
        resume = threading.Event()

        class Slow(Client):
            def request(self, **kw):
                waiting.set()
                resume.wait(2)
                return dict(drivable=True)

        with Stream(JOBS, False, lambda _: None, Slow) as s:
            h = Hub(s, None, dict(phrases={"暂停手机": dict(op="pause", jobs=["one"])}))
            h.command(dict(op="run", id="a", job="one"))
            self.assertTrue(waiting.wait(2))
            h.command(dict(op="intent", id="b", text="暂停手机。"))
            resume.set()
            self.assertTrue(s.wait(2))
            self.assertEqual(s.results["a"], "cancelled")
