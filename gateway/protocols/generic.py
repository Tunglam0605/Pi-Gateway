"""Safe, data-defined delimiter protocol used by optional gateway channels."""
from __future__ import annotations

from typing import Optional

from .base import FrameProtocol


class DelimiterProtocol(FrameProtocol):
    """A frame begins with ``marker`` and ends with the first ``suffix``.

    No escaping, CRC or payload interpretation is implied.  Those rules belong
    to a dedicated built-in protocol when a product protocol needs them.
    """

    def __init__(self, name: str, marker: bytes, suffix: bytes, max_frame: int) -> None:
        self.name = name
        self.marker = marker
        self.suffix = suffix
        self.max_frame = max_frame

    def frame_length(self, buffer: bytearray) -> Optional[int]:
        end = buffer.find(self.suffix, len(self.marker))
        if end >= 0:
            return end + len(self.suffix)
        if len(buffer) > self.max_frame:
            return -1
        return None
