"""Watch the text on one phone screen. Read-only: never wakes, taps or keeps the phone."""

import json
import subprocess
import time
import use_live as live

TEXT_LIMIT = 6000
FAILURES = 3
GONE_S = 2.0
LOADING_S = 6.0
FAST_S = 0.6
LEASED_S = 2.0
SLOW_S = 2.5
# What a person types is not status text.
SKIPPED = {
    "Key",
    "Keyboard",
    "SecureTextField",
    "TextField",
    "TextView",
    "SearchField",
}
STATE = ["released", "locked", "human_handoff", "human_active", "screen_private_secs"]


class PhoneReleased(RuntimeError):
    pass


def words(rows, parts):
    """Status text of visible rows, without what a person types."""
    texts = []
    for row in rows:
        if row.get("kind") in SKIPPED or row.get("kind") == "Application":
            continue
        for part in map(row.get, parts):
            if isinstance(part, str) and part.strip() and part not in texts[-2:]:
                texts.append(part)
    return "\n".join(texts)


class Screen:
    fast = FAST_S

    def __init__(self, bridge, until=None, until_gone=None):
        self.bridge = bridge
        self.until = until
        self.gone = until_gone
        self.home = None
        self.since = None
        self.failures = 0
        self.quiet = time.monotonic()
        self.last = None

    def read(self):
        view = self.bridge.call("phone_elements")
        live.require(isinstance(view, dict) and view.get("ok") is not False)
        live.require(
            not any(
                view.get(k)
                for k in ("error", "stale", "observation_omitted", "delta", "baseline")
            )
        )
        rows = view["elements"]
        live.require(isinstance(rows, list))
        # iphone-use sends visible only when it is false.
        shown = [r for r in rows if r.get("visible") is not False]
        apps = [r.get("label") for r in shown if r.get("kind") == "Application"]
        live.require(apps)
        text = words(shown, ("label", "value"))
        # Absence is only evidence on a whole, settled screen.
        whole = bool(text) and not any(
            view.get(k) for k in ("partial", "truncated", "alert")
        )
        loading = any(r.get("kind") == "ActivityIndicator" for r in shown)
        return apps[0], text, whole, loading

    def excused(self):
        """After a failed read: True when a person or the lock screen is the reason."""
        state = self.bridge.call("phone_status", fields=STATE)
        live.require(isinstance(state, dict))
        if state.get("released"):
            raise PhoneReleased()
        return bool(
            state.get("locked")
            or state.get("human_handoff")
            or state.get("human_active")
            or state.get("screen_private_secs")
        )

    def look(self, stop):
        """One read, or None while the screen may not be read. Repeated faults raise."""
        try:
            row = self.read()
            self.failures = 0
            return row
        except (RuntimeError, ValueError, KeyError, TimeoutError, subprocess.TimeoutExpired):
            self.since = None
            if stop.is_set():
                raise InterruptedError()
            try:
                excused = self.excused()
            except PhoneReleased:
                raise
            except (RuntimeError, ValueError, TimeoutError):
                excused = False  # The status is as unreachable as the screen.
            except (EOFError, OSError):
                raise ConnectionError() from None
            if not excused:
                self.failures += 1
                if self.failures >= FAILURES:
                    raise ConnectionError()
            return None
        except (EOFError, OSError):
            raise ConnectionError() from None  # The helper process is gone or missing.

    def view(self, app, text):
        view = dict(app=app, text=text[:TEXT_LIMIT])
        if self.home is not None and app != self.home:
            view["moved"] = True
        return view

    def baseline(self, stop):
        deadline = time.monotonic() + 15
        seen = False
        while True:
            row = self.look(stop)
            seen = seen or row is not None
            if row and (self.gone is None or self.gone in row[1]):
                self.home = row[0]
                self.last = row[1]
                return self.view(*row[:2])
            if row and row[2] and not row[3]:
                # Otherwise a misspelled text would count as gone immediately.
                raise LookupError()
            if time.monotonic() >= deadline:
                # The phone answered, so the text is what is missing.
                raise LookupError() if seen else ConnectionError()
            if stop.wait(1):
                raise InterruptedError()

    def decided(self, app, text, whole, loading):
        if self.until is not None:
            return self.until in text
        # Another app on top hides the text without changing it.
        if app != self.home or not whole or self.gone in text:
            self.since = None
            return False
        now = time.monotonic()
        if self.since is None:
            self.since = now
        return now - self.since >= (LOADING_S if loading else GONE_S)

    def follow(self, ms, stop, previous):
        deadline = time.monotonic() + ms / 1000
        while True:
            row = self.look(stop)
            now = time.monotonic()
            if row:
                if self.decided(*row):
                    return self.view(*row[:2]), "matched"
                if row[1] != self.last:
                    self.last = row[1]
                    self.quiet = now
            if now >= deadline:
                return previous, None
            # Reading costs the phone work, so a still screen is read less often.
            pace = self.fast if self.since or now - self.quiet < 60 else SLOW_S
            if stop.wait(min(pace if row else 2, max(0.05, deadline - now))):
                raise InterruptedError()


class Refused(RuntimeError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


class AndroidScreen(Screen):
    """Reads without taking the phone. An android-use without --observe lends it for
    30 s on every read, so those reads are given back at once and made less often."""

    # Another session is using it, it is locked, or it was switching apps.
    WAITING = {"device_busy", "screen_unavailable", "screen_changed_during_read"}

    def __init__(self, cli, env, until=None, until_gone=None):
        super().__init__(None, until, until_gone)
        # A function: jobs on one phone share the owner chosen by the first.
        self.cli = cli
        self.env = env
        self.code = None
        self.reading = None
        self.leased = True

    def ask(self, *args):
        try:
            p = subprocess.run(
                self.cli() + list(args),
                env=self.env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=20,
            )
        except subprocess.TimeoutExpired:
            raise Refused("timeout") from None
        try:
            view = json.loads(p.stdout)
        except ValueError:
            raise Refused("no_answer") from None
        if p.returncode or not isinstance(view, dict) or view.get("ok") is not True:
            raise Refused(view.get("error") if isinstance(view, dict) else None)
        return view

    def read(self):
        self.code = None
        if self.reading is None:
            text = subprocess.run(
                ["android-use", "elements", "--help"],
                env=self.env,
                capture_output=True,
                text=True,
                timeout=5,
            ).stdout
            self.reading = ["elements"] + ["--observe"] * ("--observe" in text)
        try:
            view = self.ask(*self.reading)
        except Refused as error:
            self.code = error.code
            if self.leased and error.code != "device_busy":
                self.give_back()
            raise
        # Only the reply tells: the daemon can be older than the command.
        self.leased = view.get("observed") is not True
        self.fast = LEASED_S if self.leased else FAST_S
        if self.leased:
            self.give_back()
        live.require(not any(view.get(k) for k in ("stale", "delta", "baseline")))
        app, rows = view["app"], view["elements"]
        live.require(isinstance(app, str) and app and isinstance(rows, list))
        shown = [r for r in rows if r.get("visible") is True and not self.foreign(r, app)]
        # A switch reports its state as value, which is not text on the screen.
        text = words(shown, ("label",))
        whole = bool(text) and not any(
            view.get(k) for k in ("partial", "truncated", "canvas_rendered")
        )
        loading = any(r.get("kind") == "ProgressIndicator" for r in shown)
        return app, text, whole, loading

    @staticmethod
    def foreign(row, app):
        """The status bar clock, notifications, and keyboard suggestions."""
        owner, found, _ = str(row.get("identifier") or "").partition(":id/")
        return bool(found) and owner != app and (
            owner == "com.android.systemui" or "inputmethod" in owner
        )

    def give_back(self):
        try:
            self.ask("release")
        except Refused:
            pass  # It expires by itself.

    def excused(self):
        return self.code in self.WAITING
