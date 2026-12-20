#!/usr/bin/env python3
"""TCP <-> dedicated WATCH PTY. The existing Pi gateway owns all MUX framing."""
import argparse
import os
from pathlib import Path
import select
import socket
import struct
import sys
from contextlib import ExitStack
from threading import BoundedSemaphore, Event, Lock, Thread
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from stm32_runtime_monitor.watch_wire import MAX_FRAME, pack_frame, recv_frame


def serial_exchange(fd: int, request: bytes, timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    outgoing = memoryview(pack_frame(request))
    while outgoing:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([], [fd], [], remaining)[1]:
            raise TimeoutError("WATCH serial write timeout")
        try:
            sent = os.write(fd, outgoing)
        except BlockingIOError:
            continue
        except OSError as exc:
            raise RuntimeError("WATCH serial unavailable; restart bridge to reopen PTY") from exc
        if sent == 0:
            raise RuntimeError("WATCH serial closed; restart bridge to reopen PTY")
        outgoing = outgoing[sent:]

    buffer = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise TimeoutError("WATCH serial response timeout (main busy/OTA/offline)")
        try:
            chunk = os.read(fd, MAX_FRAME)
        except BlockingIOError:
            continue
        except OSError as exc:
            raise RuntimeError("WATCH serial unavailable; restart bridge to reopen PTY") from exc
        if not chunk:
            raise RuntimeError("WATCH serial closed; restart bridge to reopen PTY")
        buffer.extend(chunk)
        while len(buffer) >= 4:
            if buffer[:2] != b"BW":
                del buffer[0]
                continue
            length = struct.unpack_from("<H", buffer, 2)[0]
            if not 5 <= length <= MAX_FRAME - 4:
                del buffer[0]
                continue
            if len(buffer) < length + 4:
                break
            response = bytes(buffer[4:length + 4])
            del buffer[:length + 4]
            if response[:4] == request[:4]:
                return response


class WatchBroker:
    """Serialize one request at a time on CH5 and isolate client transaction IDs."""

    def __init__(self, fd, timeout):
        self.fd = fd
        self.timeout = timeout
        self.transaction = 0
        self.lock = Lock()
        self.restart = Event()

    def exchange(self, request):
        with self.lock:
            if self.restart.is_set():
                raise RuntimeError("WATCH serial unavailable")
            self.transaction = (self.transaction + 1) & 0xffffffff
            internal = struct.pack("<I", self.transaction)
            try:
                response = serial_exchange(self.fd, internal + request[4:], self.timeout)
            except RuntimeError:
                self.restart.set()
                raise
        return request[:4] + response[4:]


def serve_client(client, broker, *, read_only=False):
    client.settimeout(30.0)
    while True:
        request = recv_frame(client)
        if len(request) < 6:
            raise ValueError("short WATCH request")
        if read_only and (request[4] != 1 or request[5] > 32 or len(request) != 6 + 6 * request[5]):
            raise ValueError("Fleet WATCH accepts read requests only")
        client.sendall(pack_frame(broker.exchange(request)))


def serve_connections(listeners, broker):
    slots = BoundedSemaphore(8)

    def serve(client, read_only):
        try:
            with client:
                serve_client(client, broker, read_only=read_only)
        except ConnectionError:
            pass
        except (OSError, ValueError, RuntimeError) as error:
            print(str(error), file=sys.stderr, flush=True)
        finally:
            slots.release()

    while not broker.restart.is_set():
        ready = select.select(listeners, [], [], .5)[0]
        for listener in ready:
            client, _ = listener.accept()
            if slots.acquire(blocking=False):
                Thread(target=serve, args=(client, listeners[listener]), daemon=True).start()
            else:
                client.close()
    raise RuntimeError("Restart Watch to reopen the Gateway PTY")


def main() -> int:
    import termios
    import tty
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serial", required=True, help="WATCH channel PTY supplied by the existing gateway")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--fleet-port", type=int, default=8766, help="Loopback-only, read-only Fleet listener")
    parser.add_argument("--timeout", type=float, default=2.0)
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    # Open the logical channel only, never the UART owned by the gateway.
    fd = os.open(args.serial, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    original = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        broker = WatchBroker(fd, args.timeout)
        with ExitStack() as stack:
            listeners = {}
            for host, port, read_only in ((args.listen, args.port, False), ("127.0.0.1", args.fleet_port, True)):
                listener = stack.enter_context(socket.socket())
                listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind((host, port))
                listener.listen(8)
                listeners[listener] = read_only
                print(f"WATCH bridge {host}:{port} -> {args.serial}, read_only={read_only}", flush=True)
            serve_connections(listeners, broker)
    finally:
        try:
            termios.tcsetattr(fd, termios.TCSANOW, original)
        except termios.error:
            pass  # The gateway may already have removed this PTY.
        finally:
            os.close(fd)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
