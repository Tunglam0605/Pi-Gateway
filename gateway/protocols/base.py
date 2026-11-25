"""Common interfaces for small protocol-specific frame modules."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class ProtocolAction:
    """Mode changes inferred from one complete protocol frame."""

    activate_mode: Optional[str] = None
    release_mode: Optional[str] = None


class FrameProtocol(ABC):
    """Incremental frame description used in both physical and virtual streams."""

    name: str
    marker: bytes
    max_frame: int

    @abstractmethod
    def frame_length(self, buffer: bytearray) -> Optional[int]:
        """Return complete frame length, None if partial, or -1 if invalid.

        ``buffer`` always starts with ``marker`` when this method is called.
        """

    def validate(self, frame: bytes) -> bool:
        """Validate one complete frame without changing wire data."""
        return bool(frame) and len(frame) <= self.max_frame

    def on_tx(self, frame: bytes) -> ProtocolAction:
        """Observe a complete client-to-device frame."""
        return ProtocolAction()

    def on_rx(self, frame: bytes) -> ProtocolAction:
        """Observe a complete device-to-client frame."""
        return ProtocolAction()
