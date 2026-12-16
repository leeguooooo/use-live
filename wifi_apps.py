"""Opt-in Wi-Fi app launch with local foreground checks, no generic device commands."""

from pathlib import Path
import re
import subprocess
import use_live as live
from wifi_guard import identity, RouteError
from wifi_settings import ParallelSettings, TITLE, MENU


def prepare(specs):
    live.require(isinstance(specs, dict) and 1 <= len(specs) <= 64)
    jobs = {}
    for alias, s in specs.items():
        live.require(
            isinstance(s, dict)
            and set(s) - {"mode"} == {"target", "bundle", "titles", "markers"}
            and s.get("mode", "launch") in ("launch", "ensure")
        )
        bundle = s["bundle"]
        live.require(
            isinstance(bundle, str)
            and len(bundle) <= 255
            and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*(?:\.[A-Za-z0-9-]+)+", bundle)
        )
        for field in ("titles", "markers"):
            names = s[field]
            live.require(
                type(names) is list
                and 1 <= len(names) <= 8
                and all(
                    isinstance(x, str) and x.strip() == x and 1 <= len(x) <= 96
                    for x in names
                )
            )
        live.require(not set(s["titles"]).intersection(s["markers"]))
        if bundle == "com.apple.Preferences":
            live.require(set(s["titles"]) <= TITLE and set(s["markers"]) <= MENU)
        jobs[alias] = dict(
            kind="iphone",
            target=s["target"],
            expect_app=s["titles"],
            steps=[
                dict(kind="launch_app", bundle=bundle),
                dict(kind="wait_for", expect=dict(present=[dict(kind="Application")])),
            ],
        )
    return jobs


def legacy(name):
    return (
        name != "default"
        and (
            Path.home() / ".iphone-use" / "instances" / name / "legacy-ios.json"
        ).is_file()
    )


class WiredTarget(RouteError):
    pass


def bind(plan):
    names = [job["target"] for job in plan]
    serials = set(map(identity, names))
    live.require(len(serials) == len(names))
    wired = subprocess.check_output(
        ["idevice_id", "-l"], text=True, timeout=5
    ).splitlines()
    if serials.intersection(wired):
        raise WiredTarget("wireless batch includes a wired target")
    if any(map(legacy, names)):
        from legacy_settings import Legacy

        live.require(callable(Legacy))


class Channel:
    """One adapter per device lane. Never retry a launch on a missing receipt."""

    def __init__(self, name):
        self.last = None
        self.name = name
        if legacy(name):
            from legacy_settings import Legacy

            self.device = Legacy(name)
        else:
            self.device = ParallelSettings(name)

    def close(self):
        d, self.device = self.device, None
        self.last = None
        if hasattr(d, "close"):
            d.close()

    def borrow(self, spec, before_launch=None):
        d = self.device
        # Reconnect only between explicit jobs. Never replay a launch or
        # carry a PID across a changed transport.
        if d is None or (getattr(d, "backend", None) == "Instruments" and d.hb.done()):
            self.last = None
            self.close()
            from legacy_settings import Legacy

            d = self.device = Legacy(self.name)
        prior = getattr(self, "last", None)
        self.last = None
        d.calls.clear()
        if not d.exe.is_file():
            raise RouteError("missing local Vision")
        d.ready()
        d.bundle = spec["bundle"]
        d.titles = set(spec["titles"])
        d.markers = set(spec["markers"])
        d.pid = None

        owner = self

        class App:
            fresh = None
            attempted = False

            def verify(self):
                d.available()
                proof = d.observe()
                if not d.confirm_pid():
                    raise RouteError("process mismatch")
                d.available()
                return dict(
                    matched=proof["verified"],
                    title=proof["title"],
                    marker_hits=proof["menu_hits"],
                    pid_verified=True,
                    timings=list(d.calls),
                )

            def request(self, steps=None, status=False):
                live.require(not status)
                if steps:
                    live.require(
                        not self.attempted
                        and d.pid is None
                        and steps[0]["bundle"] == d.bundle
                    )
                    self.attempted = True
                    backend = getattr(d, "backend", "CoreDevice")
                    if spec.get("mode") == "ensure" and prior and prior[0] == d.bundle:
                        # Reuse only the launch identity, never screen data or a previous verdict.
                        d.pid = prior[1]
                        proof = self.verify()
                        if proof["matched"]:
                            self.fresh = proof
                            return dict(
                                ok=True,
                                launched=False,
                                already_front=True,
                                backend=backend,
                            )
                        d.pid = None
                    d.available()
                    # A fresh observation can take seconds. Admit an actual launch only
                    # after it returns, so a replacement can still cancel the old job.
                    if before_launch is not None:
                        before_launch()
                    d.launch()
                    return dict(ok=True, launched=True, backend=backend)
                live.require(bool(d.pid))
                result = self.fresh if self.fresh is not None else self.verify()
                self.fresh = None
                if result["matched"]:
                    owner.last = (d.bundle, d.pid)
                return result

            def close(self):
                pass

        return App()
