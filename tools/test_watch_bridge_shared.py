import io
import socket
import struct
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, mock
from zipfile import ZipFile

with TemporaryDirectory() as tmp:
    with ZipFile(Path(__file__).with_name('setup-watch-pi.pyz')) as package:
        name = 'src/stm32_runtime_monitor/watch_wire.py'
        wire = package.read(name)
    path = Path(tmp) / name
    path.parent.mkdir(parents=True)
    path.write_bytes(wire)
    sys.path.insert(0, str(Path(tmp) / 'src'))
    from tools import pi_watch_bridge as bridge
    sys.path.pop(0)


class SharedWatchTests(TestCase):
    def test_each_client_gets_original_id_from_one_serial_owner(self):
        broker = bridge.WatchBroker(1, 1)
        request = struct.pack('<IBB', 7, 1, 0)
        ids = []
        def exchange(fd, payload, timeout):
            ids.append(struct.unpack_from('<I', payload)[0])
            return payload[:4] + b'\0'
        with mock.patch.object(bridge, 'serial_exchange', side_effect=exchange), ThreadPoolExecutor() as pool:
            replies = list(pool.map(broker.exchange, [request, request]))
        self.assertEqual(replies, [request[:4] + b'\0'] * 2)
        self.assertEqual(len(set(ids)), 2)

    def test_fleet_listener_cannot_forward_reset(self):
        broker = mock.Mock()
        a,b = socket.socketpair()
        with a,b:
            a.sendall(bridge.pack_frame(struct.pack('<IBB', 8, 2, 0)))
            with self.assertRaises(ValueError):
                bridge.serve_client(b,broker,read_only=True)
        broker.exchange.assert_not_called()
