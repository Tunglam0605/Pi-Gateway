"""Driver abstraction used by the gateway router."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator


class BaseDriver(ABC):
    """One gateway-owned physical transport."""

    name: str

    @abstractmethod
    async def connect(self) -> None:
        """Open the physical device."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Close the physical device."""

    @abstractmethod
    async def read_chunks(self) -> AsyncIterator[bytes]:
        """Yield byte chunks until the driver is disconnected."""

    @abstractmethod
    async def write(self, data: bytes) -> None:
        """Write one complete outbound frame."""
