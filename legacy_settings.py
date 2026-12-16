"""Paired Wi-Fi only. iOS 15 and 16 app verification via Instruments, no XCTest."""

import asyncio
from contextlib import AsyncExitStack
import ipaddress
import json
from pathlib import Path
import subprocess
import threading
import time
from pymobiledevice3.lockdown import TcpLockdownClient, SERVICE_PORT
from pymobiledevice3.service_connection import ServiceConnection
from pymobiledevice3.pair_records import get_usbmux_pairing_record
from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl
from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot
from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
from wifi_guard import identity, RouteError, ensure_legacy_idle
from wifi_settings import Settings
import use_live as live


class WirelessClient(TcpLockdownClient):
    """Budget for slow wireless dials without changing the SDK's global defaults."""

    dial_seconds = 12

    async def create_service_connection(self, port, ssl_context=None, strip_ssl=False):
        return await ServiceConnection.create_using_tcp(
            self.hostname,
            port,
            keep_alive=True,
            create_connection_timeout=self.dial_seconds,
            ssl_context=ssl_context,
            strip_ssl=strip_ssl,
        )

    @classmethod
    async def open_paired(cls, host, serial):
        record = await get_usbmux_pairing_record(serial)
        if not record:
            raise RouteError("no local pairing")
        service = await ServiceConnection.create_using_tcp(
            host,
            SERVICE_PORT,
            keep_alive=True,
            create_connection_timeout=cls.dial_seconds,
        )
        try:
            return await cls.create(
                service,
                hostname=host,
                identifier=serial,
                autopair=False,
                keep_alive=True,
                pair_record=record,
            )
        except BaseException:
            await service.close()
            raise


class Legacy(Settings):
    backend = "Instruments"

    def __init__(self, name):
        self.name = name
        self.gate = self
        self.exe = Path.home() / ".iphone-use/bin/iphone-use-ocr"
        self.calls = []
        self.serial = identity(self.name)
        record = json.loads(
            (
                Path.home() / ".iphone-use/instances" / name / "legacy-ios.json"
            ).read_text()
        )
        self.ios = record["ios"]
        if not self.ios.startswith(("15.", "16.")):
            raise RouteError("unsupported legacy version")
        self.addr = ipaddress.ip_address(record["lan_ip"])
        if (
            record["udid"] != self.serial
            or self.addr.is_loopback
            or self.addr.is_unspecified
            or not self.addr.is_private
        ):
            raise RouteError("binding")
        self.hb = None
        self.check()
        ensure_legacy_idle(self.name)
        self.available()
        self.loop = asyncio.new_event_loop()
        self.stack = AsyncExitStack()
        self.worker = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.worker.start()
        try:
            self.invoke(self.connect(), 55)
        except BaseException:
            self.close()
            raise

    def check(self):
        if (
            identity(self.name) != self.serial
            or self.serial
            in subprocess.check_output(
                ["idevice_id", "-l"], timeout=5, text=True
            ).splitlines()
        ):
            raise RouteError("legacy route")
        if self.hb and self.hb.done():
            raise RouteError("heartbeat stopped " + type(self.hb.exception()).__name__)

    async def connect(self):
        client = await WirelessClient.open_paired(str(self.addr), self.serial)
        self.stack.push_async_callback(client.close)
        if not client.paired and not await client.validate_pairing():
            raise RouteError("not paired")
        if client.udid != self.serial or client.product_version != self.ios:
            raise RouteError("id mismatch")
        self.dvt = await self.stack.enter_async_context(DvtProvider(client))
        # TcpLockdownClient starts and owns exactly one heartbeat.
        self.hb = client._heartbeat
        if self.hb is None:
            raise RouteError("missing heartbeat")
        self.process = await self.stack.enter_async_context(ProcessControl(self.dvt))
        self.info = await self.stack.enter_async_context(DeviceInfo(self.dvt))
        self.screen = await self.stack.enter_async_context(Screenshot(self.dvt))

    def invoke(self, coro, timeout):
        return asyncio.run_coroutine_threadsafe(
            asyncio.wait_for(coro, timeout), self.loop
        ).result(timeout + 3)

    def close(self):
        try:
            self.invoke(self.stack.aclose(), 12)
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.worker.join(3)
            if not self.worker.is_alive():
                self.loop.close()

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
                    "locked",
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
            raise RouteError("phone not available")

    def ready(self, wake=False):
        self.check()
        self.available()
        return dict(
            transport="wifi_tcp",
            wired=False,
            paired=True,
            verified_identity=True,
            ios=self.ios,
            heartbeat=True,
        )

    def command(self, parts, timeout):
        self.check()
        start = time.monotonic()
        kind = parts[1]
        try:
            if parts == ["process", "launch", self.bundle]:
                pid = self.invoke(
                    self.process.launch(self.bundle, kill_existing=False),
                    timeout,
                )
                result = {"process": {"processIdentifier": pid}}
            elif kind == "screenshot":
                time.sleep(0.55)
                data = self.invoke(self.screen.get_screenshot(), timeout)
                if not data.startswith(b"\x89PNG"):
                    raise RouteError("invalid screenshot")
                Path(parts[-1]).write_bytes(data)
                result = {}
            else:
                raise ValueError()
            self.check()
            return result
        finally:
            self.calls.append(
                [
                    kind,
                    round(1000 * (time.monotonic() - start), 1),
                    0 if "result" in locals() else 1,
                ]
            )

    def confirm_pid(self):
        self.check()
        begin = time.monotonic()
        active = self.invoke(self.info.is_running_pid(self.pid), 25)
        self.calls.append(
            [
                "processes",
                round(1000 * (time.monotonic() - begin), 1),
                0 if active else 1,
            ]
        )
        return bool(active)
