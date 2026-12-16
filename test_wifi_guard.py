import unittest
from unittest.mock import patch
from wifi_guard import Wifi, select_route, RouteError


class WifiOnly(unittest.TestCase):
    def setUp(self):
        self.row = dict(
            hardwareProperties=dict(udid="fixture"),
            connectionProperties=dict(
                transportType="localNetwork",
                tunnelState="connected",
                pairingState="paired",
                tunnelIPAddress="fd00::1",
            ),
        )

    def test_route(self):
        self.assertEqual(select_route([self.row], "fixture", set())["state"], "wifi")
        for change in (
            dict(transportType="wired"),
            dict(tunnelState="disconnected"),
            dict(pairingState="unpaired"),
            dict(tunnelIPAddress=""),
        ):
            row = dict(
                self.row,
                connectionProperties=dict(self.row["connectionProperties"], **change),
            )
            self.assertNotEqual(select_route([row], "fixture", set())["state"], "wifi")
        self.assertNotEqual(
            select_route([self.row], "fixture", {"fixture"})["state"], "wifi"
        )
        self.assertNotEqual(
            select_route([self.row, self.row], "fixture", set())["state"], "wifi"
        )

    @patch("wifi_guard.identity", return_value="fixture")
    @patch("wifi_guard.core")
    def test_no_wake_of_wired_target(self, core, identity):
        gate = Wifi(["default"])
        with (
            patch.object(
                gate, "sample", return_value={"default": {"state": "not_wifi"}}
            ),
            self.assertRaises(RouteError),
        ):
            gate.ready(wake=True)
        core.assert_not_called()

    @patch("wifi_guard.identity", return_value="fixture")
    @patch("wifi_guard.core")
    def test_reread_on_wake(self, core, identity):
        gate = Wifi(["default"])
        down = {"default": {"state": "wifi_down"}}
        up = {"default": {"state": "wifi"}}
        with patch.object(gate, "sample", side_effect=[down, down, up]):
            self.assertEqual(gate.ready(wake=True), up)
        self.assertEqual(core.call_args.kwargs["seconds"], 65)

    def test_wireless_read_does_not_create_controller(self):
        import use_live
        from live_stream import Stream

        jobs = {"probe": dict(kind="iphone", target="qa-radio", check="wireless")}
        with (
            patch("use_live.Bridge") as bridge,
            patch(
                "wifi_guard.wireless_health",
                return_value=dict(wireless=True, verified_identity=True, ios="15.4.1"),
            ),
        ):
            with Stream(jobs, False, lambda x: None) as session:
                session.command(dict(op="run", id="r", job="probe"))
            bridge.assert_not_called()
            self.assertEqual(session.results, {"r": "matched"})
        with self.assertRaises(ValueError):
            use_live.validate([dict(jobs["probe"], steps=[dict(kind="back")])], True)

    @patch("use_live.Bridge")
    def test_legacy_connection_protected(self, bridge):
        from wifi_guard import ensure_legacy_idle

        client = bridge.return_value
        for state in (
            {},
            {"released": False},
            {"released": True, "runner": True},
            {"released": True, "owner_lease_remaining_secs": 15},
            {"released": True, "reconnecting": True},
        ):
            client.call.return_value = state
            with self.assertRaises(RouteError):
                ensure_legacy_idle("test")
        client.call.return_value = {"released": True}
        ensure_legacy_idle("test")
        self.assertEqual(client.close.call_count, 6)
        bridge.assert_called_with("test", observer=True)
