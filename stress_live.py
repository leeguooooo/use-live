"""No phone, UI, microphone, model or network access. Offline scheduler and transport checks."""

from live_stream import Stream
from live_hub import Hub
import json, statistics, time, base64, random


def run():
    jobs = {
        n: dict(kind=k, target=t, until="fixture")
        for n, k, t in [
            ("first", "iphone", "qa-first"),
            ("second", "android", "45451"),
            ("third", "chrome", "qa-third"),
        ]
    }

    class Client:
        def __init__(self, j):
            self.name = j["target"]

        def request(self, status=False):
            return {"result": "fixture", "target": self.name}

        def close(self):
            pass

    rows = []
    times = []
    with Stream(jobs, False, rows.append, Client) as s:
        h = Hub(
            s,
            None,
            dict(
                predict=True,
                feeds=["first"],
                phrases={"check": dict(op="run", jobs=list(jobs))},
            ),
        )
        for i in range(1000):
            start = time.perf_counter()
            h.command(dict(op="intent", id=f"t{i}", text="check"))
            if not s.wait(3) or not all(
                s.results.get(f"t{i}_{k}") == "matched" for k in [1, 2, 3]
            ):
                raise ValueError("incomplete")
            times.append((time.perf_counter() - start) * 1000)
        if len(s.seen) != 3000:
            raise ValueError("unexpected dispatch")
        src = bytearray(random.Random(27).randbytes(256 * 256 * 4))
        sizes = []
        for i in range(20):
            src[i] ^= 1
            h.command(
                dict(
                    op="push",
                    job="first",
                    width=256,
                    height=256,
                    pixels=base64.b64encode(src).decode(),
                    seq=i + 1,
                    epoch=1,
                )
            )
            sizes.append(len(json.dumps(rows[-1])))
            rows.pop()
    return dict(
        fixture=True,
        trials=len(times),
        jobs=len(s.seen),
        successes=sum(v == "matched" for v in s.results.values()),
        p50_ms=round(statistics.median(times), 4),
        p95_ms=round(sorted(times)[949], 4),
        frame_bytes=sizes[0],
        patch_median_bytes=statistics.median(sizes[1:]),
    )


if __name__ == "__main__":
    print(json.dumps(run()))
