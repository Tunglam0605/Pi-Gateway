"""Persistent client for the company's existing newline CLI protocol."""
import socket
import threading
import time


def encode_command(tokens):
    """Return command bytes and the verified reply line count."""
    tokens = list(tokens)
    if any(not isinstance(t, str) or any(c in t for c in "\r\n\0") for t in tokens):
        raise ValueError("Invalid command token")
    if len(tokens) in (2, 3) and tokens[0] == "move" and tokens[1] in "FBLRS" and len(tokens[1]) == 1:
        if len(tokens) == 3:
            if tokens[1] not in ("F", "B"):
                raise ValueError("Company TCP backend accepts speed for F/B only; L/R speed is unsupported")
            if not tokens[2].isascii() or not tokens[2].isdecimal() or not 0 <= int(tokens[2]) <= 255:
                raise ValueError("Speed must be an integer in 0..255")
        lines = 1
    elif len(tokens) == 2 and tokens[0] == "lift" and tokens[1] in ("up", "down", "stop", "status"):
        lines = 5 if tokens[1] == "status" else 1
    elif tokens == ["param", "app", "version"]:
        lines = 1
    else:
        raise ValueError("Supported original commands: move, lift, param app version")
    return (" ".join(tokens) + "\n").encode("ascii"), lines


class ControllerClient:
    def __init__(self, host="127.0.0.1", port=5523, timeout=2.0, *, sock=None):
        # A successful connection itself requests Service in the original server.
        self.sock = sock if sock is not None else socket.create_connection((host, port), timeout)
        self.timeout = timeout
        self.sock.settimeout(timeout)
        self._lock = threading.Lock()
        self._buffer = bytearray()

    def is_connected(self):
        """Peek on a duplicate without taking the transaction lock or consuming data.

        Controller sockets already use nonblocking kernel IO (positive Python
        timeout). A zero-timeout duplicate avoids Python's per-call timeout wait
        while a concurrent lift transaction owns the original socket.
        """
        sock = self.sock
        if sock is None:
            return False
        try:
            with sock.dup() as probe:
                probe.settimeout(0)
                try:
                    return bool(probe.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT))
                except BlockingIOError:
                    return True
        except OSError:
            return False

    def command(self, tokens):
        wire, lines = encode_command(tokens)
        with self._lock:
            if self.sock is None:
                raise ConnectionError("Controller session closed; no automatic reconnect")
            deadline = time.monotonic() + self.timeout
            try:
                self.sock.settimeout(self.timeout)
                self.sock.sendall(wire)
                while self._buffer.count(b"\n") < lines:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Controller reply timeout; command outcome unknown")
                    self.sock.settimeout(remaining)
                    data = self.sock.recv(4096)
                    if not data:
                        raise ConnectionError("Controller disconnected; command outcome unknown")
                    self._buffer.extend(data)
                    if len(self._buffer) > 8192:
                        raise ConnectionError("Controller reply exceeds bounded buffer")
                end = 0
                for _ in range(lines):
                    end = self._buffer.index(10, end) + 1
                reply = bytes(self._buffer[:end]).decode("utf-8", errors="replace")
                del self._buffer[:end]
                return reply
            except (OSError, TimeoutError, ConnectionError):
                self.sock.close()
                self.sock = None
                self._buffer.clear()
                raise

    def close(self):
        with self._lock:
            if self.sock is not None:
                self.sock.close()
                self.sock = None
