"""Per-driver priority scheduler that preserves whole-frame TX atomicity."""

from __future__ import annotations

import asyncio
import itertools
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from .drivers.base import BaseDriver


@dataclass(order=True)
class _TxItem:
    sort_priority: int
    sequence: int
    payload: bytes = field(compare=False)
    completion: asyncio.Future = field(compare=False)
    transmit: Callable[[bytes], Awaitable[None]] = field(compare=False)


class TxScheduler:
    """Send one complete frame at a time, priority first and FIFO on ties."""

    def __init__(self, driver: BaseDriver, max_queue: int = 4096) -> None:
        self.driver = driver
        self.queue: asyncio.PriorityQueue = asyncio.PriorityQueue(
            maxsize=max_queue
        )
        self._sequence = itertools.count()
        self._worker: Optional[asyncio.Task] = None
        self._start_lock = asyncio.Lock()

    async def start(self) -> None:
        async with self._start_lock:
            if self._worker is None:
                self._worker = asyncio.create_task(
                    self._run(), name=f"{self.driver.name}-tx"
                )

    async def stop(self) -> None:
        if self._worker is None:
            return
        self._worker.cancel()
        try:
            await self._worker
        except asyncio.CancelledError:
            pass
        self._worker = None
        while not self.queue.empty():
            item = self.queue.get_nowait()
            if not item.completion.done():
                item.completion.set_exception(
                    RuntimeError("TX scheduler stopped")
                )

    async def enqueue(
        self, payload: bytes, priority: int, transmit: Optional[Callable[[bytes], Awaitable[None]]] = None
    ) -> asyncio.Future:
        if self._worker is None:
            await self.start()
        loop = asyncio.get_running_loop()
        completion = loop.create_future()
        item = _TxItem(
            -int(priority), next(self._sequence), bytes(payload), completion, transmit or self.driver.write
        )
        await self.queue.put(item)
        return completion

    async def submit(self, payload: bytes, priority: int) -> None:
        completion = await self.enqueue(payload, priority)
        await completion

    async def _run(self) -> None:
        while True:
            item = await self.queue.get()
            try:
                await item.transmit(item.payload)
            except Exception as error:
                if not item.completion.done():
                    item.completion.set_exception(error)
            else:
                if not item.completion.done():
                    item.completion.set_result(None)
            finally:
                self.queue.task_done()
