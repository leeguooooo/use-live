"""Bounded operational metadata from opt-in CLI streams; never forward user content."""

import json
import re
import subprocess

PHASES = frozenset(
    "command validate build narration narration_check tts asr text_check capture_encode normalize verification release_encode output".split()
)
STATES = frozenset(
    "running completed failed detached submission_unknown cancelled".split()
)
OUTCOMES = frozenset(
    "completed incomplete failed schema_violation unparseable cancelled".split()
)


def receipt(target):
    # Only the status command reads a local receipt without opening or resending.
    result = subprocess.run(
        ["chatgpt-use", "status", target],
        input="",
        text=True,
        capture_output=True,
        timeout=8,
        check=True,
    )
    obj = json.loads(result.stdout)
    if (
        obj["request_id"] != target
        or obj["state"] not in STATES
        or obj["submitted"] not in ("yes", "no", "unknown")
    ):
        raise ValueError("invalid receipt")
    outcome = obj.get("outcome")
    return dict(
        state=obj["state"],
        submitted=obj["submitted"],
        outcome=outcome if outcome is None or outcome in OUTCOMES else "other",
    )


def motion(line):
    data = json.loads(line)
    phase, event = data["phase"], data["event"]
    if phase not in PHASES or event not in (
        "start",
        "progress",
        "finish",
        "cached",
        "error",
    ):
        raise ValueError("unknown progress event")
    row = dict(phase=phase, event=event)
    if event == "progress":
        n, total = data["frames"], data["total"]
        if (
            type(n) is not int
            or type(total) is not int
            or not 0 <= n <= total
            or not total
        ):
            raise ValueError("invalid counts")
        row["percent_floor"] = 10 * ((10 * n) // total)
    return row


def image(line):
    # The display text is advisory. A saved marker does not verify a file.
    plain = re.sub(r"\x1b\[[0-9;]*m", "", line)
    matched = re.match(r"^\[\s*\d+\.\d+s\]\s+(.+)", plain)
    if matched:
        for prefix, phase in (
            ("requesting", "request"),
            ("waiting for reference uploads", "upload"),
            ("generating", "generate"),
            ("downloading image", "download"),
            ("✓ saved → ", "saved_marker"),
        ):
            if matched[1].startswith(prefix):
                return dict(phase=phase)
    return None


def stream(kind, source, emit):
    last = None
    count = 0
    for line in source:
        if len(line) > 1048576:
            raise ValueError("line too long")
        if not line.strip():
            continue
        row = motion(line) if kind == "motion" else image(line)
        if (
            row is None
            or row == last
            and (kind == "image" or row["event"] in ("cached", "progress"))
        ):
            continue
        last = row
        count += 1
        emit(dict(kind=kind, seq=count, **row))
    if not count:
        raise ValueError("no known progress events")
    return count
