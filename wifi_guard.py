"""Check paired, named iPhones against macOS CoreDevice without starting a Runner."""

import ipaddress
import json
import os
import plistlib
import subprocess
from pathlib import Path


class RouteError(RuntimeError):
    pass


def identity(target):
    # Use only the configured hardware IDs, never credentials, addresses or device names.
    suffix = "" if target == "default" else "." + target
    values = []
    for part, key in (("", "IPHONE_USE_UDID"), (".runner", "IPU_RUNNER_UDID")):
        name = "com.leeguoo.iphone-use" + part + suffix
        path = Path.home() / "Library/LaunchAgents" / (name + ".plist")
        if not path.is_file() or path.is_symlink() or path.stat().st_uid != os.getuid():
            raise RouteError("no local binding")
        with path.open("rb") as f:
            cfg = plistlib.load(f)
        if cfg["Label"] != name:
            raise RouteError("instance mismatch")
        values.append(cfg["EnvironmentVariables"][key])
    if not values[0] or values[0] != values[1]:
        raise RouteError("ambiguous device")
    return values[0]


def core(*args, seconds=10):
    p = subprocess.run(
        [
            "xcrun",
            "devicectl",
            *args,
            "--timeout",
            str(seconds),
            "--quiet",
            "--json-output",
            "-",
        ],
        capture_output=True,
        timeout=seconds + 5,
    )
    if p.returncode:
        return {}
    return json.loads(p.stdout)["result"]


def select_route(rows, serial, cabled):
    choices = [x for x in rows if x.get("hardwareProperties", {}).get("udid") == serial]
    if len(choices) != 1:
        return dict(state="unknown")
    row = choices[0]
    c = row.get("connectionProperties", {})
    state = "not_wifi"
    if (
        serial not in cabled
        and c.get("transportType") == "localNetwork"
        and c.get("pairingState") == "paired"
    ):
        state = (
            "wifi"
            if c.get("tunnelState") == "connected" and c.get("tunnelIPAddress")
            else "wifi_down"
        )
    return dict(
        state=state,
        model=row.get("hardwareProperties", {}).get("marketingName"),
        ios=row.get("deviceProperties", {}).get("osVersionNumber"),
        transport=c.get("transportType"),
        tunnel=c.get("tunnelState"),
        paired=c.get("pairingState") == "paired",
        wired=serial in cabled,
    )


class Wifi:
    def __init__(self, names):
        self.targets = {name: identity(name) for name in names}
        if len(self.targets) != len(set(self.targets.values())) or not names:
            raise RouteError("duplicate or empty device set")

    def sample(self):
        rows = core("list", "devices").get("devices", [])
        cabled = set(
            subprocess.check_output(
                ["idevice_id", "-l"], text=True, timeout=5, stderr=subprocess.DEVNULL
            ).splitlines()
        )
        result = {}
        for name, serial in self.targets.items():
            if identity(name) != serial:
                raise RouteError("device binding changed")
            result[name] = select_route(rows, serial, cabled)
        return result

    def ready(self, wake=False):
        rows = self.sample()
        if wake:
            for name, details in rows.items():
                if (
                    details["state"] == "wifi_down"
                    and self.sample()[name]["state"] == "wifi_down"
                ):
                    core(
                        "device",
                        "info",
                        "details",
                        "--device",
                        self.targets[name],
                        seconds=65,
                    )
            rows = self.sample()
        if any(r["state"] != "wifi" for r in rows.values()):
            raise RouteError(
                ", ".join(name + "=" + str(r["state"]) for name, r in rows.items())
            )
        return rows


def ensure_legacy_idle(name):
    # The phone can end an existing heartbeat when another client starts one.
    # Never run this short diagnostic against an active managed connection.
    from use_live import Bridge

    observer = Bridge(name, observer=True)
    try:
        state = observer.call("phone_status")
    finally:
        observer.close()
    if (
        not isinstance(state, dict)
        or state.get("released") is not True
        or any(
            state.get(k)
            for k in (
                "owner",
                "owner_lease_remaining_secs",
                "human_handoff",
                "human_active",
                "screen_private_secs",
                "ended_on_phone",
                "runner_parked",
                "reconnecting",
                "runner",
                "drivable",
            )
        )
    ):
        raise RouteError("legacy connection busy or unavailable")


def legacy_info(name):
    path = Path.home() / ".iphone-use" / "instances" / name / "legacy-ios.json"
    record = json.loads(path.read_text())
    u = identity(name)
    addr = ipaddress.ip_address(record["lan_ip"])

    def check():
        if (
            record["udid"] != u
            or not addr.is_private
            or addr.is_unspecified
            or addr.is_loopback
            or u
            in subprocess.check_output(
                ["idevice_id", "-l"], text=True, timeout=5
            ).splitlines()
            or identity(name) != u
        ):
            raise RouteError("legacy target not wireless")

    check()
    ensure_legacy_idle(name)
    exe = (
        Path.home()
        / "Applications/iPhoneUse.app/Contents/MacOS/iphone-use-legacy-launch"
    )
    p = subprocess.run(
        [exe, "info", "--udid", u, "--host", str(addr)],
        capture_output=True,
        text=True,
        timeout=55,
    )
    check()
    if (
        p.returncode
        or ("UniqueDeviceID: " + u) not in p.stdout.splitlines()
        or "heartbeat up" not in p.stdout
        or "EnableWifiConnections: Some(true)" not in p.stdout
    ):
        raise RouteError("legacy identity or heartbeat")
    return {"wireless": True, "verified_identity": True, "ios": record["ios"]}


def wireless_health(name):
    """Read-only, always wireless. A heartbeat is not a UI control receipt."""
    if (
        name != "default"
        and (
            Path.home() / ".iphone-use" / "instances" / name / "legacy-ios.json"
        ).is_file()
    ):
        return legacy_info(name)
    gate = Wifi([name])
    gate.ready(wake=True)
    info = core(
        "device", "info", "lockState", "--device", gate.targets[name], seconds=45
    )
    if type(info.get("passcodeRequired")) is not bool:
        raise RouteError("no reply from paired device")
    route = gate.ready()[name]
    return dict(wireless=True, verified_identity=True, ios=route["ios"])
