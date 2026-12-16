"""Paired CoreDevice app verification, defaulting to Settings. No USB fallback and no retained screen data."""

import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time
from wifi_guard import Wifi, RouteError
import use_live as live

TITLE = {"Settings", "设置", "設定", "設定項目", "Réglages"}
MENU = {
    "Wi-Fi",
    "WLAN",
    "无线局域网",
    "Bluetooth",
    "蓝牙",
    "藍牙",
    "General",
    "通用",
    "一般",
    "蜂窝网络",
    "行動服務",
    "Airplane Mode",
    "飞行模式",
    "機内モード",
    "VPN",
    "Battery",
    "电池",
    "電池",
    "Mobile Service",
    "Cellular",
    "モバイル通信",
    "バッテリー",
    "機内モード",
    "インターネット共有",
}


def evidence(rows, h, titles=TITLE, markers=MENU):
    labels = [
        (r["text"].strip(), r["rect"][1] / h) for r in rows if r["confidence"] >= 0.45
    ]
    title = any(text in titles and y < 0.27 for text, y in labels)
    menu = len({text for text, _ in labels if text in markers})
    return dict(title=title, menu_hits=menu, verified=title and menu >= 1)


class Settings:
    bundle = "com.apple.Preferences"
    titles = TITLE
    markers = MENU

    def __init__(self, name):
        self.name = name
        self.gate = Wifi([name])
        self.exe = Path.home() / ".iphone-use/bin/iphone-use-ocr"
        self.attempted = False
        self.calls = []

    def command(self, parts, timeout):
        self.gate.ready()
        start = time.monotonic()
        r = subprocess.run(
            [
                "xcrun",
                "devicectl",
                "device",
                *parts[:2],
                "--device",
                self.gate.targets[self.name],
                "--json-output",
                "-",
                "--quiet",
                "--timeout",
                str(timeout),
                *parts[2:],
            ],
            env={
                k: v
                for k, v in os.environ.items()
                if not k.startswith("DEVICECTL_CHILD_")
            },
            capture_output=True,
            timeout=timeout + 6,
        )
        self.calls.append(
            [parts[1], round(1000 * (time.monotonic() - start), 1), r.returncode]
        )
        if r.returncode:
            msg = (r.stdout + r.stderr).lower()
            reason = next(
                (
                    x
                    for x in (
                        "locked",
                        "not supported",
                        "not permitted",
                        "timed out",
                        "not available",
                        "failed to launch",
                        "permission",
                        "unknown option",
                    )
                    if x.encode() in msg
                ),
                "unavailable",
            )
            raise RouteError(parts[1] + " " + reason)
        return json.loads(r.stdout)["result"]

    def available(self):
        b = live.Bridge(self.name, observer=True)
        try:
            s = b.call("phone_status")
        finally:
            b.close()
        if (
            not isinstance(s, dict)
            or s.get("released") is not True
            or any(
                s.get(k)
                for k in (
                    "owner",
                    "drivable",
                    "owner_lease_remaining_secs",
                    "human_handoff",
                    "human_active",
                    "screen_private_secs",
                    "reconnecting",
                    "runner",
                    "runner_parked",
                    "ended_on_phone",
                )
            )
        ):
            raise RouteError("device in use or parked")

    def ready(self):
        self.gate.ready(wake=True)
        self.available()
        if not self.exe.is_file():
            raise RouteError("local Vision helper missing")
        if self.command(["info", "lockState"], 45).get("passcodeRequired") is not False:
            raise RouteError("device locked")

    def launch(self):
        self.attempted = True
        result = self.command(["process", "launch", self.bundle], 55)
        self.pid = result.get("process", {}).get("processIdentifier")
        if type(self.pid) is not int or self.pid <= 0:
            raise RouteError("missing launch receipt")

    def confirm_pid(self):
        if self.bundle != "com.apple.Preferences":
            rows = self.command(
                [
                    "info",
                    "processes",
                    "--filter",
                    "processIdentifier == " + str(self.pid),
                ],
                45,
            )["runningProcesses"]
            return any(x.get("processIdentifier") == self.pid for x in rows)
        rows = self.command(["info", "processes", "--search", "Preferences"], 45)[
            "runningProcesses"
        ]
        return any(
            r.get("processIdentifier") == self.pid
            and str(r.get("executable", "")).endswith("/Preferences.app/Preferences")
            for r in rows
        )

    def observe(self):
        if not getattr(self, "pid", None):
            raise RouteError("no launch")
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "check.png"
            self.command(["capture", "screenshot", "--destination", str(file)], 35)
            with file.open("rb") as f:
                h = struct.unpack(">I", f.read(24)[20:24])[0]
            t = time.monotonic()
            rows = json.loads(
                subprocess.check_output(
                    [self.exe, str(file)], stderr=subprocess.DEVNULL, timeout=65
                )
            )
            self.calls.append(["vision", round(1000 * (time.monotonic() - t), 1), 0])
            self.gate.ready()
            return evidence(rows, h, self.titles, self.markers)


if __name__ == "__main__":
    import sys
    from contextlib import ExitStack

    target = sys.argv[1]
    with ExitStack() as stack:
        live.acquire([dict(kind="iphone", target=target)], stack)
        device = Settings(target)
        try:
            device.ready()
            print("ready", flush=True)
            device.launch()
            print("launched", flush=True)
            print(device.observe())
        except Exception as error:
            print(
                type(error).__name__,
                str(error) if isinstance(error, RouteError) else "",
                flush=True,
            )
            raise SystemExit(1)
        finally:
            print(device.calls)


class ParallelSettings(Settings):
    """Only two independent, read-only operations may overlap after a launch receipt."""

    parallel = True

    def launch(self):
        self.pid = None
        self.checked = None
        self.parallel_ms = 0
        super().launch()

    def observe(self):
        if not self.parallel:
            return super().observe()
        from concurrent.futures import ThreadPoolExecutor

        if type(self.pid) is not int or self.pid <= 0:
            raise RouteError("missing receipt")
        self.gate.ready()
        begin = time.monotonic()
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(super().confirm_pid)
            evidence = super().observe()
            ok = pending.result()
        self.parallel_ms = round((time.monotonic() - begin) * 1000, 2)
        self.gate.ready()
        if not ok:
            raise RouteError("launch PID mismatch")
        self.checked = self.pid
        return evidence

    def confirm_pid(self):
        if not self.parallel:
            return super().confirm_pid()
        return bool(self.pid and self.pid == self.checked)
