"""Recovery must start with a new command; it cannot re-submit a pending mutation."""

import unittest
from unittest.mock import patch, Mock
import live_stream
import wifi_apps


class Recovery(unittest.TestCase):
    @patch("use_live.Bridge")
    def test_ended_read_stream_is_not_retried(self, ctor):
        failed = Mock()
        failed.call.side_effect = EOFError()
        ok = Mock()
        ok.call.return_value = {"drivable": True}
        ctor.side_effect = [failed, ok]
        with live_stream.Stream(
            {"a": dict(kind="iphone", target="qa-recovery", check="drivable")},
            False,
            lambda _: None,
        ) as s:
            s.command(dict(op="run", job="a", id="first"))
            self.assertTrue(s.wait(2))
            self.assertEqual(s.results["first"], "failed")
            self.assertEqual(ctor.call_count, 1)
            failed.close.assert_called_once()
            s.command(dict(op="run", job="a", id="second"))
            self.assertTrue(s.wait(2))
            self.assertEqual(s.results["second"], "matched")
        self.assertEqual(ctor.call_count, 2)
        failed.call.assert_called_once()
        ok.call.assert_called_once()

    @patch("wifi_apps.legacy", return_value=True)
    def test_lost_phone_never_carries_pid_across_connections(self, _):
        mod = Mock()
        a, b = Mock(), Mock()
        a.backend = "Instruments"
        a.hb.done.return_value = True
        mod.Legacy.side_effect = [a, b]
        b.calls = []
        with patch.dict("sys.modules", {"legacy_settings": mod}):
            ch = wifi_apps.Channel("test")
            ch.last = ("app.test", 44)
            h = ch.borrow(
                dict(
                    mode="ensure",
                    titles=["Heading"],
                    markers=["Field"],
                    bundle="app.test",
                )
            )
            self.assertIsNone(ch.last)
            self.assertTrue(h.request([dict(bundle="app.test")])["launched"])
        a.close.assert_called_once()
        a.launch.assert_not_called()
        b.observe.assert_not_called()
        b.launch.assert_called_once()

    @patch("wifi_apps.legacy", return_value=True)
    def test_failed_reopen_does_not_close_dead_loop_twice(self, _):
        mod = Mock()
        old, new = Mock(), Mock()
        old.backend = "Instruments"
        old.hb.done.return_value = True
        new.calls = []
        mod.Legacy.side_effect = [old, TimeoutError(), new]
        spec = dict(
            mode="ensure", titles=["Heading"], markers=["Field"], bundle="app.test"
        )
        with patch.dict("sys.modules", {"legacy_settings": mod}):
            ch = wifi_apps.Channel("qa")
            with self.assertRaises(TimeoutError):
                ch.borrow(spec)
            self.assertIsNone(ch.device)
            ch.borrow(spec)
            ch.close()
        old.close.assert_called_once()
        new.close.assert_called_once()
        new.launch.assert_not_called()

    @patch("wifi_apps.subprocess.check_output", return_value="second-id\n")
    @patch("wifi_apps.identity", side_effect=["one-id", "second-id"])
    def test_wired_batch_rejected_before_traffic(self, identity, cabled):
        with self.assertRaises(wifi_apps.WiredTarget):
            wifi_apps.bind([dict(target="a"), dict(target="b")])

    def test_output_disconnected_discards_before_input(self):
        dev = Mock()

        def fail(row):
            raise BrokenPipeError()

        with live_stream.Stream(
            {"a": dict(kind="iphone", target="qa-output", steps=[dict(kind="back")])},
            True,
            fail,
            lambda _: dev,
        ) as s:
            s.command(dict(op="run", id="job", job="a"))
            self.assertTrue(s.output_closed)
            self.assertTrue(s.closing)
        dev.request.assert_not_called()
