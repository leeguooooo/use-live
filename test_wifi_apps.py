import json, threading, unittest
from pathlib import Path
from unittest.mock import patch, Mock
import wifi_apps as apps
from wifi_settings import Settings, ParallelSettings
from wifi_guard import RouteError
from live_stream import Stream, catalog_check


class AppTests(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads(
            Path(__file__).with_name("example-wifi-apps.json").read_text()
        )["second_settings"]

    def test_restrict(self):
        for kw in (
            dict(titles=[]),
            dict(markers=["设置"]),
            dict(bundle="--foo"),
            dict(args=[]),
            dict(bundle="com.example\nApp"),
        ):
            with self.assertRaises(ValueError):
                apps.prepare({"test": dict(self.spec, **kw)})
        with self.assertRaises(ValueError):
            catalog_check(apps.prepare({"test": self.spec}), False)

    @patch("wifi_apps.identity", return_value="same")
    def test_duplicate(self, _):
        with self.assertRaises(ValueError):
            apps.bind([dict(target="one"), dict(target="two")])

    @patch("wifi_settings.Wifi")
    def test_parallel(self, _):
        d = ParallelSettings("qa")
        d.pid = 11
        sync = threading.Barrier(2, timeout=2)

        def pid():
            sync.wait()
            return True

        def capture():
            sync.wait()
            return {"verified": True}

        with (
            patch.object(Settings, "confirm_pid", side_effect=pid),
            patch.object(Settings, "observe", side_effect=capture),
        ):
            self.assertTrue(d.observe()["verified"])
            self.assertTrue(d.confirm_pid())
            d.pid = 12
            self.assertFalse(d.confirm_pid())

    @patch("wifi_settings.Wifi")
    def test_bad_pid(self, _):
        d = ParallelSettings("qa")
        d.pid = 1
        with (
            patch.object(Settings, "confirm_pid", return_value=False),
            patch.object(Settings, "observe", return_value={"verified": True}),
        ):
            with self.assertRaises(RouteError):
                d.observe()

    @patch("wifi_apps.legacy", return_value=False)
    @patch("wifi_apps.ParallelSettings")
    def test_persistent(self, ctor, _):
        d = ctor.return_value
        d.observe.return_value = dict(verified=True, title=True, menu_hits=2)

        def launch():
            d.pid = 345

        d.launch.side_effect = launch
        d.calls = []
        d.backend = "qa"
        d.confirm_pid.return_value = True
        specs = {"demo": dict(self.spec, target="qa-device")}
        rows = []
        with Stream(apps.prepare(specs), True, rows.append) as s:
            s.apps = specs
            for k in ["a", "b"]:
                s.command(dict(op="run", job="demo", id=k))
        self.assertEqual(s.results, {"a": "matched", "b": "matched"})
        self.assertEqual(d.launch.call_count, 2)
        ctor.assert_called_once()
        d.close.assert_called_once()

    def test_uncertain_never_relaunch(self):
        ch = apps.Channel.__new__(apps.Channel)
        d = ch.device = Mock()
        d.calls = []
        d.launch.side_effect = TimeoutError()
        handle = ch.borrow(self.spec)
        with self.assertRaises(TimeoutError):
            handle.request([dict(bundle=self.spec["bundle"])])
        d.launch.assert_called_once()
        d.observe.assert_not_called()

    def test_ensure_revalidates_every_screen_and_launches_on_change(self):
        ch = apps.Channel.__new__(apps.Channel)
        d = ch.device = Mock()
        d.calls = []
        d.launch.side_effect = lambda: setattr(d, "pid", 17)
        d.confirm_pid.return_value = True
        d.observe.side_effect = [
            dict(title=x, verified=x, menu_hits=int(x))
            for x in (True, True, False, True)
        ]
        for should_launch in (True, False, True):
            h = ch.borrow(dict(self.spec, mode="ensure"))
            self.assertEqual(
                h.request([dict(bundle=self.spec["bundle"])])["launched"], should_launch
            )
            self.assertTrue(h.request()["matched"])
        self.assertEqual(d.observe.call_count, 4)
        self.assertEqual(d.launch.call_count, 2)

    def test_ensure_never_uses_old_success_after_lost_pid(self):
        ch = apps.Channel.__new__(apps.Channel)
        d = ch.device = Mock()
        d.calls = []
        ch.last = (self.spec["bundle"], 17)
        d.confirm_pid.return_value = False
        h = ch.borrow(dict(self.spec, mode="ensure"))
        with self.assertRaises(RouteError):
            h.request([dict(bundle=self.spec["bundle"])])
        d.launch.assert_not_called()
        self.assertIsNone(ch.last)

    @patch("wifi_apps.legacy", return_value=False)
    @patch("wifi_apps.ParallelSettings")
    def test_cancel_during_ensure_prevents_late_launch(self, ctor, _):
        d = ctor.return_value
        d.calls = []
        d.launch.side_effect = lambda: setattr(d, "pid", 17)
        d.confirm_pid.return_value = True
        specs = {"demo": dict(self.spec, target="qa-cancel", mode="ensure")}
        rows = []
        with Stream(apps.prepare(specs), True, rows.append) as s:
            s.apps = specs
            d.observe.return_value = dict(title=True, verified=True, menu_hits=1)
            s.command(dict(op="run", job="demo", id="a"))
            self.assertTrue(s.wait(2))

            def changed():
                s.command(dict(op="cancel", job="demo"))
                return dict(title=False, verified=False, menu_hits=0)

            d.observe.side_effect = changed
            s.command(dict(op="run", job="demo", id="b"))
            self.assertTrue(s.wait(2))
            self.assertEqual(s.results, dict(a="matched", b="cancelled"))
        self.assertEqual(d.launch.call_count, 1)
        self.assertFalse(rows[-1]["issued"])
