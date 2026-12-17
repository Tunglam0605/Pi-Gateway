"""Chạy từ thư mục Pi-Gateway bằng python3 -m unittest tools.test_service_checklist."""
import os
from pathlib import Path
import pty
import struct
import unittest
from unittest.mock import patch

from agvctl2 import checklist as c
from agvctl2.service_client import ServiceClient, crc8, encode_frame, SERVICE_CONFIG


class ChecklistTest(unittest.TestCase):
    def test_rate(self):
        self.assertEqual(c.rate((100,179),200,-179),20)
        self.assertEqual(c.rate((0xffffffce,-179),50,179),-20)
        self.assertIsNone(c.rate((100,10),100,11))
        self.assertIsNone(c.rate((100,10),601,11))

    def test_pty(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        path = os.ttyname(slave)
        client = ServiceClient(path, timeout=0.05)
        self.addCleanup(client.close)
        os.close(slave)
        with self.assertRaises(BlockingIOError):
            ServiceClient(path)
        self.assertEqual(crc8(b'123456789'), 0xf4)
        def frame(payload):
            return encode_frame(client._ident+1, SERVICE_CONFIG, payload, session=client.session)
        for cmd, sizes in c.LENGTHS.items():
            for n in sizes:
                data = bytearray([cmd,0,1])+bytearray(n-3)
                if cmd == 12 and n == 27:
                    struct.pack_into('<4BIfff',data,7,1,1,0,0,1105,1,2,3)
                if cmd == 15:
                    struct.pack_into('<11B4If', data, 3, 69,6,4,2,1,1,1,0,1,0,1,200,65539,123,150,-178.5)
                query = frame(bytes([cmd,0]))
                os.write(master, frame(data))
                payload = c.read_config(client, cmd)
                self.assertEqual(payload, data)
                self.assertEqual(os.read(master,20), query)
                lines, _ = c.describe(cmd,payload)
                if cmd == 15:
                    self.assertIn('-178.50', lines[-1])
                    self.assertIn('phải 1', lines[2])
                if cmd == 12 and n == 27:
                    self.assertIn('1105',lines[-1])
        bad = bytearray(frame(b'\x0f\x00\x00'))
        bad[-2] ^= 1
        os.write(master,bad)
        with self.assertRaises(TimeoutError):
            c.read_config(client,15)
        with self.assertRaises(ValueError):
            c.read_config(client,14)

    def test_manual_commands(self):
        data = bytearray(131)
        data[7],data[29],data[32] = 1,51,1
        for page, command, expected in [
            (7,'both 7',(7,[6,7])), (7,'right 255',(7,[1,255])),
            (7,'head 0',(7,[2,0])), (7,'tail 1',(7,[3,1])),
            (8,'volume 100',(7,[5,100])), (8,'track 0',(7,[4,0])),
            (4,'eye 51 1',(11,[4,51,1])), (4,'eye 51 0',(11,[4,51,0])),
            (4,'locate 51 10',(11,[3,51,10])), (4,'locate 0 0',(11,[3,0,0])),
            (4,'groups 63',(11,[1,63])),(4,'roi 1 6 2 5',(11,[2,1,6,2,5])),
            (4,'reset',(11,[0]))]:
            self.assertEqual(c.encode_test(page,command,data),(expected[0],bytes(expected[1])))
        for page,command in [(7,'left 8'),(8,'track 30'),(4,'eye 52 1'),(4,'groups 64'),
                             (4,'roi 1 1 2 3'),(4,'locate 51 61'),(7,'track 1')]:
            with self.assertRaises(ValueError):
                c.encode_test(page,command,data)
        data[7] = 2
        for command in ('eye 51 1','locate 51 2'):
            with self.assertRaises(ValueError):
                c.encode_test(4,command,data)

    def test_power(self):
        data = bytearray(22)
        for hw in (3,5,6):
            data[11] = hw
            for pin in (5,7):
                with self.assertRaises(ValueError):
                    c.encode_test(6,f'o{pin} 1',data)
                if hw == 6:
                    self.assertEqual(c.encode_test(6,f'o{pin} 1 confirm',data),(14,bytes([pin,1])))
                    self.assertEqual(c.encode_test(6,f'o{pin} 0',data),(14,bytes([pin,0])))
                else:
                    with self.assertRaises(ValueError):
                        c.encode_test(6,f'o{pin} 1 confirm',data)

    def test_ch8_only(self):
        from unittest.mock import Mock, call
        win, client = Mock(), Mock()
        win.getmaxyx.return_value = 30,120
        win.getch.side_effect = [50,c.curses.KEY_UP,-1,51,117,-1,106,-1,55,*map(ord,'both 2'),10,113]
        def config(cmd, *args):
            return bytes([cmd,0,1])+bytes(c.LENGTHS.get(cmd,(3,))[0]-3)
        client.config.side_effect = config
        with patch.object(c,'ServiceClient',return_value=client), \
             patch('socket.create_connection',side_effect=AssertionError('Không dùng TCP')), \
             patch.object(c.curses,'set_escdelay',create=True), \
             patch.object(c.curses,'wrapper',lambda f,*args:f(win,*args)), \
             patch('sys.argv',['agvctl2','--speed','40']):
            c.main()
        self.assertEqual(client.move.call_args_list,[call('F',40),call()])
        self.assertEqual(client.lift.call_args_list,[call('up'),call('down')])
        client.config.assert_any_call(7,bytes([6,2]))
        client.open_test.assert_called_once()
        client.close_test.assert_called_once()
        client.close.assert_called_once()

    def test_session(self):
        with patch.object(ServiceClient, '__init__', return_value=None):
            client = ServiceClient()
        with patch.object(client,'request',return_value=bytes([1,0,1])) as send:
            client.open_test()
            self.assertTrue(client.close_test())
            with self.assertRaises(ValueError):
                client.config(6)
            self.assertEqual([x.args[1].hex() for x in send.call_args_list],['010004','010000'])

    def test_ch8_and_vda_separate(self):
        import asyncio
        from gateway.config import load_gateway_config
        from gateway.router import GatewayRouter, encode_frame as mux_frame
        class Driver:
            name = 'test-uart'
            async def write(self, frame):
                channel = frame[3]
                size = int.from_bytes(frame[5:7], 'little')
                body = frame[9:9+size]
                if channel == 8:
                    self.service_request = body
                    body = encode_frame(12, SERVICE_CONFIG, bytes([1,0,1]), session=123)
                await router.handle_physical_bytes(mux_frame(channel, 0, body, max_payload=480))
        driver = Driver()
        router = GatewayRouter(load_gateway_config(Path(__file__).resolve().parents[1]/'gateway.yaml'),driver)
        received = {}
        async def simulate():
            from unittest.mock import AsyncMock
            for key in ('vda','service'):
                received[key] = AsyncMock(return_value=True)
                router._channels[key].port.write_to_client = received[key]
            req = encode_frame(12, SERVICE_CONFIG, bytes([1,0,1]), session=123)
            vda = bytes.fromhex('fd 01 00 05 00 00 00 00')
            vda += bytes([crc8(vda),254])
            try:
                await router.handle_virtual_bytes('service',req[:7])
                await asyncio.gather(router.handle_virtual_bytes('vda',vda),
                                     router.handle_virtual_bytes('service',req[7:]))
                self.assertEqual(driver.service_request,req)
                received['vda'].assert_awaited_once_with(vda)
                received['service'].assert_awaited_once_with(req)
            finally:
                await router.scheduler.stop()
        asyncio.run(simulate())
