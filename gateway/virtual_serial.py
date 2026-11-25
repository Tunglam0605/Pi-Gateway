"""Linux PTY endpoints exposed as stable virtual serial paths."""

from __future__ import annotations

import asyncio
import errno
import logging
import os
from pathlib import Path
from typing import Awaitable, Callable, Optional

try:
    import pty
    import tty
    import termios
except ImportError:  # pragma: no cover - Windows development host
    pty = None
    tty = None


BytesHandler = Callable[[bytes], Awaitable[None]]


class VirtualSerialPort:
    """One PTY master owned by gatewayd and one stable symlink for a client."""

    def __init__(
        self,
        name: str,
        path: Path,
        on_bytes: BytesHandler,
        *,
        read_size: int = 4096,
    ) -> None:
        self.name = name
        self.path = Path(path)
        self.on_bytes = on_bytes
        self.read_size = read_size
        self._master_fd: Optional[int] = None
        self._client_connected = False
        self._read_task: Optional[asyncio.Task] = None
        self._write_lock = asyncio.Lock()
        self._logger = logging.getLogger(f"gateway.pty.{name}")
        self._idle_delay = 0.002

    @property
    def active(self) -> bool:
        return self._master_fd is not None

    @property
    def client_connected(self) -> bool:
        """True while a client has the PTY slave side open.

        This is a transport-status hint only. It never inspects payload.
        """
        return self._client_connected

    def _next_idle_delay(self, had_data: bool) -> float:
        """Return a bounded idle delay and reset it immediately after traffic."""
        if had_data:
            self._idle_delay = 0.002
            return self._idle_delay
        delay = self._idle_delay
        self._idle_delay = min(0.020, self._idle_delay * 2)
        return delay

    async def start(self) -> None:
        if self.active:
            return
        if pty is None or tty is None:
            raise RuntimeError("virtual serial ports require Linux/Unix PTY support")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(self.path):
            if not self.path.is_symlink():
                raise RuntimeError(
                    f"refusing to replace non-symlink path: {self.path}"
                )
            self.path.unlink()

        master_fd, slave_fd = pty.openpty()
        try:
            tty.setraw(slave_fd)
            slave_path = os.ttyname(slave_fd)
            os.set_blocking(master_fd, False)
            os.symlink(slave_path, self.path)
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            raise
        finally:
            try:
                os.close(slave_fd)
            except OSError:
                pass

        self._master_fd = master_fd
        self._read_task = asyncio.create_task(
            self._read_loop(), name=f"pty-{self.name}-read"
        )
        self._logger.info("virtual serial ready: %s -> %s", self.path, slave_path)

    def discard_input(self) -> None:
        """Drop pending client writes at an OTA boundary; keep the PTY open."""
        if self._master_fd is not None:
            try:
                termios.tcflush(self._master_fd, termios.TCIFLUSH)
            except OSError as error:
                if error.errno not in {errno.EIO, errno.ENXIO}:
                    raise

    async def stop(self) -> None:
        task, self._read_task = self._read_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

        master_fd, self._master_fd = self._master_fd, None
        self._client_connected = False
        if master_fd is not None:
            try:
                os.close(master_fd)
            except OSError:
                pass

        if self.path.is_symlink():
            try:
                self.path.unlink()
            except OSError:
                pass

    async def _read_loop(self) -> None:
        while self._master_fd is not None:
            master_fd = self._master_fd
            try:
                data = os.read(master_fd, self.read_size)
            except BlockingIOError:
                # A non-blocking PTY master is EAGAIN when the slave is open
                # but idle; it is EIO while no client owns the slave side.
                self._client_connected = True
                await asyncio.sleep(self._next_idle_delay(False))
                continue
            except OSError as error:
                if error.errno in {errno.EIO, errno.ENXIO}:
                    self._client_connected = False
                    self._next_idle_delay(True)
                    await asyncio.sleep(0.05)
                    continue
                raise

            if data:
                self._client_connected = True
                self._next_idle_delay(True)
                await self.on_bytes(bytes(data))
            else:
                await asyncio.sleep(self._next_idle_delay(False))

    async def write_to_client(self, data: bytes) -> bool:
        payload = memoryview(bytes(data))
        if not payload:
            return True

        async with self._write_lock:
            while payload:
                if self._master_fd is None:
                    return False
                try:
                    written = os.write(self._master_fd, payload)
                except BlockingIOError:
                    self._client_connected = True
                    await asyncio.sleep(0.002)
                    continue
                except OSError as error:
                    if error.errno in {errno.EIO, errno.ENXIO}:
                        self._client_connected = False
                        return False
                    raise

                if written <= 0:
                    raise OSError("short PTY write")
                self._client_connected = True
                payload = payload[written:]
        return True
