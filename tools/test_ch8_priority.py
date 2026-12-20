"""Exercise B300 UART arbitration without a physical serial port."""
import asyncio
from pathlib import Path
import unittest

import runpy
import struct
service = runpy.run_path(str(Path(__file__).with_name("service-check")))
encode_frame = service["encode_service"]
REQUEST = struct.Struct("<HBBIIhh")
from gateway.config import load_gateway_config
from gateway.router import GatewayRouter


class ControlPriorityTests(unittest.IsolatedAsyncioTestCase):
    async def test_service_precedes_waiting_vda_for_all_requests(self):
        class Driver:
            name = "fake-uart"

            async def write(self, data):
                raise AssertionError("Test unexpectedly attempted physical I/O")

        router = GatewayRouter(load_gateway_config(Path(__file__).resolve().parents[1] / "gateway.yaml"),
                               Driver())
        order = []
        entered = asyncio.Event()
        finish_watch = asyncio.Event()

        async def exchange(_write, channel, key, data):
            order.append(channel.profile)
            if channel.profile == "watch":
                entered.set()
                await finish_watch.wait()

        router.turns.exchange = exchange
        move = encode_frame(1, 1, REQUEST.pack(2, 2, 0, 1, 1, 5, 5))
        for request, expected in ((move, ["watch", "service", "vda"]),
                                  (encode_frame(1, 2, struct.pack("<H", 16)), ["watch", "service", "vda"]),
                                  (encode_frame(1, 3, struct.pack("<H", 18)), ["watch", "service", "vda"])):
            order.clear()
            entered.clear()
            finish_watch.clear()
            watch = asyncio.create_task(router.handle_virtual_bytes("watch", b"BW\x05\x00abcde"))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                vda_request = bytes.fromhex("fd 01 00 01 00 00 00 00 00 fe")
                vda = asyncio.create_task(router.handle_virtual_bytes("vda", vda_request))
                service = asyncio.create_task(router.handle_virtual_bytes("service", request))
                await asyncio.sleep(0)
                finish_watch.set()
                await asyncio.gather(watch, vda, service)
                self.assertEqual(order, expected)
            finally:
                finish_watch.set()
                await asyncio.gather(watch, return_exceptions=True)
                await router.scheduler.stop()
