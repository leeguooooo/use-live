import json
import subprocess
import threading
import unittest
from unittest.mock import patch
import live_screen
import use_live as live
from live_screen import AndroidScreen, PhoneReleased, Screen


def screen(text, app="Shop", **extra):
    rows = [dict(kind="Application", label=app), dict(kind="StaticText", label=text)]
    return dict(dict(ok=True, elements=rows), **extra)


def droid(text, app="shop.app", **extra):
    rows = [dict(kind="StaticText", label=text, visible=True)]
    return dict(dict(ok=True, app=app, elements=rows), **extra)


class Phone:
    """Answers one entry per read; the last one stays."""

    def __init__(self, *views, **state):
        self.views = list(views)
        self.state = state
        self.names = []

    def call(self, name, **args):
        self.names.append(name)
        if name == "phone_status":
            if isinstance(self.state, Exception):
                raise self.state
            return self.state
        view = self.views.pop(0) if len(self.views) > 1 else self.views[0]
        if view is None:
            raise RuntimeError("MCP error")
        if isinstance(view, Exception):
            raise view
        return view


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.now = 0
        clock = patch.object(live_screen.time, "monotonic", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.stop = threading.Event()

        def wait(seconds=None):
            self.now += seconds
            return False

        self.stop.wait = wait

    def follow(self, phone, seconds=15, **condition):
        page = Screen(phone, **condition)
        first = page.baseline(self.stop)
        view, state = page.follow(seconds * 1000, self.stop, first)
        self.assertLessEqual(set(phone.names), {"phone_elements", "phone_status"})
        return view, state

    def test_text_gone(self):
        view, state = self.follow(Phone(screen("Unpaid"), screen("Paid")), until_gone="Unpaid")
        self.assertEqual((view["text"], state), ("Paid", "matched"))

    def test_another_app_or_an_unfinished_screen_is_not_gone(self):
        for other in (
            screen("Chats", app="Chat"),
            screen("x", alert=dict(text="Allow?")),
            screen("x", partial=True),
            dict(ok=True, elements=[dict(kind="Application", label="Shop")]),
        ):
            _, state = self.follow(Phone(screen("Unpaid"), other), until_gone="Unpaid")
            self.assertIsNone(state)

    def test_a_short_gap_is_not_gone(self):
        phone = Phone(screen("Unpaid"), screen("x"), screen("x"), screen("Unpaid"))
        self.assertIsNone(self.follow(phone, until_gone="Unpaid")[1])

    def test_expected_text_in_another_app_is_marked(self):
        phone = Phone(screen("Cart"), screen("Paid", app="Wallet"))
        view, state = self.follow(phone, until="Paid")
        self.assertEqual((state, view["moved"]), ("matched", True))

    def test_waits_for_a_person_and_reports_a_lost_phone(self):
        phone = Phone(screen("Unpaid"), None, locked=True)
        self.assertIsNone(self.follow(phone, 60, until_gone="Unpaid")[1])
        with self.assertRaises(ConnectionError):
            self.follow(Phone(screen("Unpaid"), None), 60, until_gone="Unpaid")
        with self.assertRaises(PhoneReleased):
            self.follow(Phone(screen("Unpaid"), None, released=True), until_gone="Unpaid")

    def test_one_fault_does_not_end_the_watch(self):
        for fault in (TimeoutError(), RuntimeError("MCP error")):
            phone = Phone(screen("Unpaid"), fault, screen("Paid"))
            phone.state = fault  # The status call fails with it.
            self.assertEqual(self.follow(phone, until_gone="Unpaid")[1], "matched")

    def test_a_dead_bridge_is_unreachable(self):
        with self.assertRaises(ConnectionError):
            self.follow(Phone(screen("Unpaid"), EOFError()), until_gone="Unpaid")

    def test_absent_text_cannot_be_gone(self):
        with self.assertRaises(LookupError):
            self.follow(Phone(screen("Paid")), until_gone="Unpiad")

    def test_typed_and_hidden_text_is_left_out(self):
        view = screen("Unpaid")
        view["elements"] += [
            dict(kind="TextField", label="Note", value="TYPED"),
            dict(kind="StaticText", label="HIDDEN", visible=False),
        ]
        self.assertEqual(Screen(Phone(view)).read()[1], "Unpaid")

    def test_a_still_screen_is_read_less_often(self):
        phone = Phone(screen("Unpaid"))
        self.follow(phone, 60, until_gone="Unpaid")
        busy = len(phone.names)
        self.follow(phone, 600, until_gone="Unpaid")
        self.assertLess(len(phone.names) - busy, busy * 5)

    def test_an_unreadable_text_at_the_start_is_a_missing_text(self):
        with self.assertRaises(LookupError):
            self.follow(Phone(screen("x", partial=True)), until_gone="Unpaid")

    def android(self, *views, seconds=15, observe=False, slow_help=0, **condition):
        """The CLI, one view or error code per read. Returns the outcome and the calls."""
        views, calls, slow = list(views), [], [slow_help]

        def run(args, **_):
            if args[-1] == "--help":
                if slow[0]:
                    slow[0] -= 1
                    raise subprocess.TimeoutExpired(args, 5)
                return subprocess.CompletedProcess(args, 0, "--observe" if observe else "--since")
            calls.append(args[-1])
            if args[-1] == "release":
                return subprocess.CompletedProcess(args, 0, '{"ok":true}')
            view = views.pop(0) if len(views) > 1 else views[0]
            if isinstance(view, str):
                view = dict(ok=False, error=view)
            return subprocess.CompletedProcess(args, 0 if view["ok"] else 1, json.dumps(view))

        page = AndroidScreen(lambda: ["android-use"], {}, **condition)
        with patch.object(live_screen.subprocess, "run", run):
            first = page.baseline(self.stop)
            return page.follow(seconds * 1000, self.stop, first), calls

    def test_android_text_gone_and_the_phone_is_given_back(self):
        (view, state), calls = self.android(droid("Unpaid"), droid("Paid"), until_gone="Unpaid")
        self.assertEqual((view["text"], state), ("Paid", "matched"))
        self.assertEqual(calls, ["elements", "release"] * (len(calls) // 2))

    def test_android_observing_never_takes_the_phone(self):
        views = [droid(text, observed=True) for text in ("Unpaid", "Paid")]
        (_, state), calls = self.android(*views, observe=True, until_gone="Unpaid")
        self.assertEqual((state, set(calls)), ("matched", {"--observe"}))

    def test_a_slow_start_of_the_command_is_tried_again(self):
        views = [droid(text, observed=True) for text in ("Unpaid", "Paid")]
        (_, state), _ = self.android(*views, observe=True, slow_help=1, until_gone="Unpaid")
        self.assertEqual(state, "matched")

    def test_an_older_daemon_is_given_the_phone_back(self):
        (_, state), calls = self.android(
            droid("Unpaid"), droid("Paid"), observe=True, until_gone="Unpaid"
        )
        self.assertEqual(state, "matched")
        self.assertEqual(calls, ["--observe", "release"] * (len(calls) // 2))

    def test_android_waits_while_busy_locked_or_elsewhere(self):
        for other in (
            "device_busy",
            "screen_unavailable",
            "screen_changed_during_read",
            droid("x", app="com.android.systemui"),
            droid("x", canvas_rendered=True),
        ):
            (_, state), calls = self.android(
                droid("Unpaid"), other, seconds=60, until_gone="Unpaid"
            )
            self.assertIsNone(state)
            if other == "device_busy":
                self.assertEqual(calls.count("release"), 1)

    def test_a_failed_read_on_an_older_daemon_is_given_back_too(self):
        _, calls = self.android(
            droid("Unpaid"), "screen_unavailable", observe=True, until_gone="Unpaid"
        )
        self.assertEqual(calls, ["--observe", "release"] * (len(calls) // 2))

    def test_android_lost(self):
        with self.assertRaises(ConnectionError):
            self.android(droid("Unpaid"), "daemon_unreachable", seconds=60, until_gone="Unpaid")

    def test_android_leaves_out_typed_hidden_and_system_text(self):
        view = droid("Unpaid")
        view["elements"] += [
            dict(kind="TextField", label="TYPED", value="TYPED", visible=True),
            dict(kind="StaticText", label="HIDDEN", visible=False),
            dict(kind="StaticText", label="12:31", visible=True, identifier="com.android.systemui:id/clock"),
            dict(kind="Button", label="TYPED", visible=True, identifier="com.google.android.inputmethod.latin:id/s"),
            dict(kind="Switch", label="Sound", value="1", visible=True),
        ]
        (first, _), _ = self.android(view, seconds=1, until="Paid")
        self.assertEqual(first["text"], "Unpaid\nSound")

    def test_validation(self):
        base = dict(kind="iphone", target="qa", samples=2, wait_change_ms=60000)
        for good in (base, dict(base, kind="android", target="8765")):
            live.validate([dict(good, until_gone="Unpaid")], False)
            live.validate([dict(good, until="Paid")], False)
        for bad in (base, dict(base, until="a", samples=1), dict(base, until="a", reload_every=60)):
            with self.assertRaises(ValueError):
                live.validate([bad], False)


if __name__ == "__main__":
    unittest.main()
