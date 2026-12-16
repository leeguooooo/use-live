"""Single-device versus grouped status interpretation with a real on-device model.
Only uses synthetic, static records. No tool or device invocation by the model.
"""

import json
import statistics
import subprocess
import time
import use_live as live

cases = [
    (93, 88, False, False),
    (10, 85, True, False),
    (20, 19, False, True),
    (84, 55, True, True),
    (1, 0, False, False),
    (20, 21, True, False),
]


def task(case):
    a, b, c, d = case
    values = [
        (
            "adb",
            dict(status=2, health=2, level=l, scale=100, voltage=4300, temperature=342),
        )
        for l in (a, b)
    ]
    values += [("iphone", dict(ok=True, drivable=v)) for v in (c, d)]
    events = []
    for key, (kind, view) in zip("ABCD", values):
        events.append(
            live.encode(dict(kind=kind, target=key, seq=1, **live.frame(None, view, 0)))
        )
    expected = [
        k if problem else "-"
        for k, problem in zip("ABCD", (a < 20, b < 20, not c, not d))
    ]
    return events, expected


def invoke(p, records):
    p.stdin.write(json.dumps(records) + "\n")
    p.stdin.flush()
    row = json.loads(p.stdout.readline())
    if "error" in row:
        raise RuntimeError("model error")
    return row


def trial(p, case, mode):
    records, expected = task(case)
    start = time.monotonic()
    if mode in ("checked", "local"):
        checked = []
        for raw in records:
            obj = json.loads(raw)
            test = "low_battery" if obj["kind"] == "adb" else "drivable"
            status = live.check_view(test, obj["full"])
            checked.append(dict(target=obj["target"], attention=status["attention"]))
        records = [live.encode(r) for r in checked]
    expect = [x for x in expected if x != "-"]
    replies = (
        []
        if mode == "local"
        else [
            invoke(p, x)
            for x in ([[r] for r in records] if mode == "individual" else [records])
        ]
    )
    ms = round(1000 * (time.monotonic() - start), 2)
    answer = (
        [x["target"] for x in checked if x["attention"]]
        if mode == "local"
        else [x for r in replies for x in r["answer"].split() if x != "NONE"]
    )
    if any(
        not r["answer"].strip()
        or ("NONE" in r["answer"] and r["answer"].strip() != "NONE")
        for r in replies
    ):
        answer = ["invalid"]
    usage = {k: sum(r[k] for r in replies) for k in ("input", "output", "cached")}
    return dict(
        expected=expect,
        answer=answer,
        success=answer == expect,
        ms=ms,
        calls=len(replies),
        **usage,
        total=usage["input"] + usage["output"],
        replies=replies,
    )


def main():
    p = subprocess.Popen(
        ["./model_bench"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    modes = ["individual", "grouped", "checked", "local"]
    data = {k: [] for k in modes}
    try:
        warmup = invoke(p, ['{"kind":"iphone","target":"Z","full":{"drivable":true}}'])
        for i, case in enumerate(cases):
            for mode in modes[i % 4 :] + modes[: i % 4]:
                row = trial(p, case, mode)
                data[mode].append(row)
                time.sleep(1)
    finally:
        p.stdin.close()
        p.wait(timeout=15)
    summary = {
        k: dict(
            median_ms=statistics.median(x["ms"] for x in rows),
            **{
                key: sum(r[key] for r in rows)
                for key in ("calls", "input", "output", "cached", "total", "success")
            },
        )
        for k, rows in data.items()
    }
    print(
        json.dumps(
            dict(warmup=warmup, summary=summary, cases=cases, results=data), indent=2
        )
    )


if __name__ == "__main__":
    main()
