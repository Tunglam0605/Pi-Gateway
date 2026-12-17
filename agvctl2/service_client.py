"""CH8 qua PTY Gateway hoặc cổng nối tiếp trực tiếp của máy tính."""

import os
import select
import secrets
import struct

import threading
import time
if os.name == "posix":
    import fcntl
    import termios
    import tty

from .diagnostics import decode_diagnostics

MAX_PAYLOAD = 432
SERVICE_CONFIG = 0x1A
KINDS = (16, 17, 18, 19, SERVICE_CONFIG)


def crc8(data):
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ (7 if crc & 128 else 0)) & 255
    return crc


def encode_frame(ident, kind, payload=b"", *, session=0):
    if not 0 <= ident <= 65535 or kind not in KINDS or len(payload) > MAX_PAYLOAD:
        raise ValueError("Invalid Service frame")
    raw = b"\xfd" + struct.pack("<HBIQ", ident, kind, len(payload), session) + payload
    return raw + bytes((crc8(raw), 254))


class Decoder:
    def __init__(self):
        self.buffer = bytearray()

    def reset(self):
        self.buffer.clear()

    def feed(self, data):
        # Consume incrementally so even untrusted large chunks cannot grow
        # the retained buffer beyond a single maximum-sized frame.
        found = []
        for byte in data:
            self.buffer.append(byte)
            while self.buffer:
                if self.buffer[0] != 253:
                    del self.buffer[0]
                    continue
                if len(self.buffer) < 8:
                    break
                ident, kind, length = struct.unpack_from("<HBI", self.buffer, 1)
                if length > MAX_PAYLOAD:
                    del self.buffer[0]
                    continue
                total = length + 18
                if len(self.buffer) < total:
                    break
                if self.buffer[total - 1] != 254 or crc8(self.buffer[:total - 2]) != self.buffer[total - 2]:
                    del self.buffer[0]
                    continue
                if kind in KINDS:
                    session = struct.unpack_from("<Q", self.buffer, 8)[0]
                    found.append((ident, kind, bytes(self.buffer[16:total - 2]), session))
                del self.buffer[:total]
        return found


class ServiceClient:
    def __init__(self, path="/run/b300/tty-service", timeout=0.2, *, serial_port=None):
        self.timeout = timeout
        self._lock = threading.Lock()
        self._decoder = Decoder()
        self._ident = 0
        self.session = secrets.randbits(64) or 1
        self.requests = 0
        self.timeouts = 0
        self.serial = None
        if serial_port:
            from serial import Serial
            from gateway.transports.mux_v1 import B300MuxDecoder, encode_frame as mux_encode
            self.mux = B300MuxDecoder()
            self.mux_encode = mux_encode
            self.serial = Serial(serial_port, 230400, timeout=timeout, write_timeout=timeout,
                                 exclusive=True if os.name == "posix" else None)
            self.fd = self.serial
            return
        if os.name != "posix":
            raise ValueError("Chọn cổng COM bằng --serial.")
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            # Resource ownership only; does not alter vehicle operating rules.
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._attrs = termios.tcgetattr(self.fd)
            tty.setraw(self.fd, termios.TCSANOW)
            termios.tcflush(self.fd, termios.TCIFLUSH)
        except BaseException:
            os.close(self.fd)
            self.fd = None
            raise

    def request(self, kind, payload=b""):
        with self._lock:
            if self.fd is None:
                raise ConnectionError("Service endpoint closed")
            if self._ident >= 65535:
                raise ConnectionError("Service request IDs exhausted; reopen the session")
            self._ident += 1
            ident = self._ident
            wire = encode_frame(ident, kind, bytes(payload), session=self.session)
            deadline = time.monotonic() + self.timeout
            offset = 0
            self.requests += 1
            try:
                if self.serial:
                    packet = self.mux_encode(8, ident, wire)
                    if self.serial.write(packet) != len(packet):
                        raise TimeoutError("Chưa gửi hết khung MUX.")
                    while time.monotonic() < deadline:
                        self.serial.timeout = max(0, deadline - time.monotonic())
                        data = self.serial.read(self.serial.in_waiting or 1)
                        for frame in self.mux.feed(data):
                            if frame.channel_id == 8:
                                for i,k,response,session in self._decoder.feed(frame.payload):
                                    if (i,k,session) == (ident,kind,self.session):
                                        return response
                    raise TimeoutError("Main không phản hồi MUX CH8.")
                while offset < len(wire):
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([], [self.fd], [], max(0, remaining))[1]:
                        raise TimeoutError("Service write timeout; outcome unknown")
                    try:
                        sent = os.write(self.fd, wire[offset:])
                    except BlockingIOError:
                        continue
                    if sent == 0:
                        raise ConnectionError("Service endpoint disconnected")
                    offset += sent
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not select.select([self.fd], [], [], max(0, remaining))[0]:
                        raise TimeoutError("Service response timeout; no automatic command replay")
                    try:
                        data = os.read(self.fd, 4096)
                    except BlockingIOError:
                        continue
                    if not data:
                        raise ConnectionError("Service endpoint disconnected")
                    for got_id, got_kind, response, session in self._decoder.feed(data):
                        if (got_id, got_kind, session) == (ident, kind, self.session):
                            return response
            except TimeoutError:
                self.timeouts += 1
                self._decoder.reset()
                if self.serial:
                    self.mux.reset()
                raise

    def config(self, cmd, data=b""):
        """CH8 Main B300. Phản hồi 1 của lệnh ghi chỉ xác nhận đã vào queue."""
        if cmd not in (1,2,3) and cmd not in range(7, 16):
            raise ValueError("CH8 Config hỗ trợ lệnh 1–3 và 7–15.")
        code = struct.pack("<H", cmd)
        reply = self.request(SERVICE_CONFIG, code + bytes(data))
        if len(reply) < 3 or reply[:2] != code or reply[2] not in (0, 1):
            raise ValueError("Phản hồi Config CH8 không hợp lệ.")
        return reply

    def open_test(self):
        """Gửi đúng một yêu cầu, không tự giành phiên sau khi nguồn khác nhả."""
        if not self.config(1, b"\x04")[2]:
            raise RuntimeError("Kiểm tra STOP, bàn nâng, phiên CH2/CH8 và phiên bản Main.")

    def move(self, direction="N", speed=0):
        if direction not in ("N","F","B","L","R") or not (speed == 0 if direction == "N" else 1 <= speed <= 255):
            raise ValueError("Sai hướng hoặc tốc độ.")
        return bool(self.config(2, bytes((ord(direction), speed)))[2])

    def lift(self, action):
        return bool(self.config(3, bytes([{"up":2, "down":1}[action]]))[2])

    def close_test(self):
        return bool(self.config(1, b"\x00")[2])

    def close(self):
        with self._lock:
            if self.fd is not None:
                if self.serial:
                    self.serial.close()
                    self.fd = None
                    return
                try:
                    termios.tcsetattr(self.fd, termios.TCSANOW, self._attrs)
                except termios.error:
                    pass
                os.close(self.fd)
                self.fd = None


class DiagnosticsMonitor:
    PERIOD_S = 0.1  # Fixed Service diagnostics rate: 10 Hz

    def __init__(self, client):
        self.client = client
        self._stop = threading.Event()
        self._thread = None
        self._state_lock = threading.Lock()
        self._sample = None
        self._error = None
        self._rate = None
        self._received = 0
        self._started = None
        self._ended = None
        self._last_received = None

    def start(self):
        self.stop()
        with self._state_lock:
            self._rate = 10
            self._received = 0
            self._sample = None
            self._error = None
            self._last_received = None
            self._started = time.monotonic()
            self._ended = None
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="b300-diag", daemon=True)
        self._thread.start()

    def _run(self):
        period = self.PERIOD_S
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                sample = decode_diagnostics(self.client.request(16))
                with self._state_lock:
                    self._sample = sample
                    self._received += 1
                    self._last_received = time.monotonic()
                    self._error = None
            except (OSError, TimeoutError, ValueError, ConnectionError) as exc:
                with self._state_lock:
                    self._error = str(exc)
                if isinstance(exc, ConnectionError):
                    break
            # Skip missed periods; never queue a catch-up burst.
            self._stop.wait(max(0, period - (time.monotonic() - started)))
        with self._state_lock:
            self._ended = time.monotonic()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
            self._thread = None

    def status(self):
        with self._state_lock:
            now = time.monotonic()
            elapsed = (self._ended or now) - self._started if self._started is not None else 0
            return dict(running=self._thread is not None and self._thread.is_alive(),
                        rate=self._rate, received=self._received,
                        measured_hz=self._received / elapsed if elapsed > 0 else 0,
                        cache_age_s=now - self._last_received if self._last_received is not None else None,
                        error=self._error, sample=self._sample)
