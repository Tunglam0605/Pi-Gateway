"""Offline Pi OTA tests. Optional OTA_TEST_HEX selects a real application."""
import os
import sys
import unittest
import zlib
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import otad
import uart
from core import image_details
from gateway import GatewayRouter, load_gateway_config
from gateway.transports.mux_v1 import encode_frame, segment_payload
from gateway.protocols.mux import MuxV1Protocol


class BootPort:
    """Model v6.5 sequential Flash, duplicate writes and a lossy ACK path."""
    def __init__(self, fw, fault):
        self.fw = fw
        self.fault = fault
        self.now = 0
        self.rx = bytearray()
        self.flash = bytearray()
        self.calls = Counter()
        self.app = False
        self.prev = b""
        self.mux = MuxV1Protocol(480)

    @property
    def in_waiting(self):
        return min(9, len(self.rx))

    def read(self, n):
        if not self.rx:
            self.now += 0.05
        data = self.rx[:n]
        del self.rx[:n]
        return bytes(data)

    def flush(self):
        pass

    def write(self, f):
        self.now += .025
        assert len(list(segment_payload(f, 480))) == 1
        wire = encode_frame(1, 0, f, max_payload=480)
        assert self.mux.validate(wire)
        cmd = f.split(b".", 2)[1]
        self.calls[cmd] += 1
        if cmd == b"INFO":
            mode = "APP" if self.app else "BOOT"
            ver = self.fw["version"] if self.app else "00060500"
            if self.fault == "older":
                ver = "00060400"
            ack = f"#.INFO.OK.{mode}.B300_F407ZE.{ver}.00030000.08010000.00000000.@".encode()
        elif cmd == b"HA20":
            ack = b"#.HA20.OK.@"
        elif cmd == b"HA21":
            self.size = int(f[8:16], 16)
            self.crc = int(f[16:24], 16)
            ack = b"#.HA21.OK.@" if self.fault != "erase" else b"#.HA21.FAIL.ERASE.@"
        elif cmd == b"HA22":
            off, n, crc = int(f[8:16], 16), int(f[16:20], 16), int(f[20:28], 16)
            data = f[28:-2]
            assert len(data) == n and zlib.crc32(data) == crc
            self.calls[off] += 1
            first = self.calls[off] == 1
            if self.fault == "lost_tx" and first:
                return
            if off == len(self.flash):
                self.flash.extend(data)
            else:
                assert self.flash[off:off+n] == data
            ack = f"#.HA22.OK.{off:08X}.{n:04X}.{crc:08X}.{len(self.flash):08X}.@".encode()
            if self.fault == "partial" and first:
                self.rx.extend(ack[:15])
                return
            if self.fault in ("silent", "older") or (self.fault == "lost_ack" and first):
                return
            if self.fault == "double_loss" and self.calls[off] <= 2:
                return
            if self.fault == "late":
                if first:
                    return
                self.rx.extend(self.prev)
                self.prev = ack
            if self.fault in ("CRC", "FLASH", "OFFSET", "NOSESSION"):
                ack = f"#.HA22.FAIL.{self.fault}.@".encode()
            if self.fault == "reset":
                ack = b"#.OTACHECK.B300_F407ZE.00060500.@"
            if isinstance(self.fault, int):
                parts = ack.split(b".")
                parts[self.fault] = b"F" * len(parts[self.fault])
                ack = b".".join(parts)
        elif cmd == b"START":
            assert len(self.flash) == self.size and zlib.crc32(self.flash) == self.crc
            self.app = True
            if self.fault == "lost_start":
                return
            ack = b"#.START.FAIL.VECTOR.@" if self.fault == "vector" else b"#.START.OK.@"
        else:
            raise AssertionError(cmd)
        self.rx.extend(ack)


class Upload(unittest.TestCase):
    def simulate(self, fault=None, fw=None):
        data = bytes(range(256))*4
        fw = fw or dict(image=data, size=len(data), version="00010003", protocol="00030000",
                        board="B300_F407ZE", manifest=dict(BOARD="B300_F407ZE", base_value=0x08010000,
                        protocol_value=0x30000, minimum_bootloader_value=0x60500))
        port = BootPort(fw, fault)
        daemon = otad.OtaDaemon()
        daemon.client = uart.B300OtaClient(port, False)
        daemon.firmware = fw
        daemon.log = daemon.audit = daemon._backup = Mock()
        with patch("time.monotonic", lambda: port.now), patch("time.sleep"):
            daemon._upload_worker("AUTO")
        self.assertEqual(port.calls[b"HA21"], 1)
        return daemon, port

    def test_recovery(self):
        for fault in (None, "lost_tx", "lost_ack", "double_loss", "late", "partial", "lost_start"):
            with self.subTest(fault=fault):
                d, p = self.simulate(fault)
                self.assertEqual(d.phase, "COMPLETE", d.progress_text)
                self.assertEqual(p.flash, d.firmware["image"])
                self.assertEqual(p.calls[b"START"], 1)
                self.assertEqual(d.sent_chunks, 3)

    def test_fail_closed(self):
        for fault, reason in [("erase", "ERASE"), ("vector", "VECTOR"), ("reset", "OTACHECK"),
                              *((s, s) for s in ("CRC", "FLASH", "OFFSET", "NOSESSION")),
                              *((i, "invalid HA22") for i in range(3, 7))]:
            with self.subTest(fault=fault):
                d, p = self.simulate(fault)
                self.assertEqual(d.phase, "WAIT_OTACHECK")
                self.assertIn(reason, d.progress_text)
                self.assertEqual(p.calls[b"START"], int(fault == "vector"))
                self.assertLessEqual(p.calls[0], 1)

    def test_unverified_bootloader_no_replay(self):
        d, p = self.simulate("older")
        self.assertEqual(p.calls[0], 1)
        self.assertIn("timeout", d.progress_text)

    def test_bounded_retry(self):
        d, p = self.simulate("silent")
        self.assertEqual(d.sent_chunks, 0)
        self.assertEqual(p.calls[0], 3)
        self.assertLess(p.now, 3)
        self.assertIn("timeout", d.progress_text)

    @unittest.skipUnless(os.getenv("OTA_TEST_HEX"), "set OTA_TEST_HEX")
    def test_real_image(self):
        fw = image_details(Path(os.environ["OTA_TEST_HEX"]))
        for fault in (None, "double_loss"):
            d, p = self.simulate(fault, fw)
            self.assertEqual(d.phase, "COMPLETE", d.progress_text)
            self.assertEqual(p.flash, fw["image"])
            self.assertEqual(d.sent_bytes, len(p.flash))
            self.assertEqual(p.calls[b"HA22"], d.sent_chunks * (3 if fault else 1))
            print(f"HEX {fault}: {len(p.flash)} bytes, {d.sent_chunks} chunks, {p.calls[b'HA22']} transmissions")


class Diagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_gateway(self):
        driver = Mock(write=AsyncMock(side_effect=OSError("offline test")))
        r = GatewayRouter(load_gateway_config(ROOT / "gateway.yaml"), driver)
        port = r._channels["ota"].port
        port.write_to_client = AsyncMock(side_effect=[True, False])
        await r.scheduler.start()
        try:
            with self.assertLogs("gateway.router", "WARNING"):
                await r.handle_virtual_bytes("ota", b"#.INFO.@")
                for i in range(3):
                    frame = bytearray(encode_frame(1, i, b"ack"))
                    if i == 1:
                        frame[-1] ^= 1
                    await r.handle_physical_bytes(frame)
            stats = r.client_status["ota"]
            for key in ("sequence_gaps", "link_crc_errors", "pty_failures", "tx_failures"):
                self.assertEqual(stats[key], 1, key)
            self.assertEqual(port.write_to_client.await_count, 2)
        finally:
            await r.scheduler.stop()
