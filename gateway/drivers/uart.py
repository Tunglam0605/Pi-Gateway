"""Async wrapper around one pyserial handle owned by gatewayd."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from .base import BaseDriver


class UartDriver(BaseDriver):
    def __init__(
        self,
        port: str,
        baudrate: int,
        *,
        name: str = "uart0",
        read_size: int = 4096,
        timeout: float = 0.05,
        write_timeout: float = 2.0,
    ) -> None:
        self.name = name
        self.port = port
        self.baudrate = baudrate
        self.read_size = read_size
        self.timeout = timeout
        self.write_timeout = write_timeout
        self._serial: Any = None
        self._lifecycle_lock = asyncio.Lock()
        self._write_lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self._serial is not None

    async def connect(self) -> None:
        async with self._lifecycle_lock:
            if self._serial is not None:
                return

            def open_port():
                import serial

                options = dict(
                    port=self.port,
                    baudrate=self.baudrate,
                    timeout=self.timeout,
                    write_timeout=self.write_timeout,
                )
                try:
                    return serial.Serial(exclusive=True, **options)
                except TypeError:
                    return serial.Serial(**options)

            self._serial = await asyncio.to_thread(open_port)

    async def disconnect(self) -> None:
        async with self._lifecycle_lock:
            async with self._write_lock:
                serial_port, self._serial = self._serial, None
        if serial_port is not None:
            await asyncio.to_thread(serial_port.close)

    def _read_ready_chunk(self, serial_port) -> bytes:
        """Wait for the first byte, then drain bytes already available.

        Calling ``serial.read(read_size)`` with a positive timeout makes pySerial
        wait for either the full requested size or the timeout. OTA ACK frames are
        much smaller than ``read_size`` and were therefore delayed by up to 50 ms
        on every HA22 request. Waiting for one byte preserves the configured idle
        timeout, while draining ``in_waiting`` returns short replies immediately.

        The protocol decoder already supports fragmented frames, so it is safe to
        return only the first byte when the remainder has not arrived yet.
        """
        first = serial_port.read(1)
        if not first:
            return b""

        remaining_capacity = max(0, self.read_size - len(first))
        if remaining_capacity == 0:
            return bytes(first)

        waiting = int(getattr(serial_port, "in_waiting", 0) or 0)
        drain_size = min(waiting, remaining_capacity)
        if drain_size <= 0:
            return bytes(first)

        return bytes(first) + bytes(serial_port.read(drain_size))

    async def read_chunks(self) -> AsyncIterator[bytes]:
        while self._serial is not None:
            serial_port = self._serial
            data = await asyncio.to_thread(
                self._read_ready_chunk, serial_port
            )
            if data:
                yield data
            else:
                await asyncio.sleep(0)

    async def write(self, data: bytes) -> None:
        if self._serial is None:
            raise RuntimeError(f"driver {self.name} is not connected")
        payload = bytes(data)
        async with self._write_lock:
            serial_port = self._serial

            def write_all() -> None:
                written = serial_port.write(payload)
                serial_port.flush()
                if written != len(payload):
                    raise OSError(
                        f"short UART write: {written}/{len(payload)}"
                    )

            await asyncio.to_thread(write_all)
