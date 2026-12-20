"""FrameProtocol adapter for the B300 MUX V1 physical-link envelope."""

from __future__ import annotations

from typing import Optional

from .base import FrameProtocol
from ..transports.mux_v1 import FRAME_OVERHEAD, HARD_MAX_PAYLOAD, SOF, VERSION, crc16_ccitt_false


class MuxV1Protocol(FrameProtocol):
    """Only validates the envelope; router owns channel-ID routing."""

    name = "mux_v1"
    marker = SOF

    def __init__(self, max_payload: int) -> None:
        self.max_payload = max_payload
        self.crc_errors = 0
        self.max_frame = FRAME_OVERHEAD + max_payload

    def frame_length(self, buffer: bytearray) -> Optional[int]:
        if len(buffer) < 9:
            return None
        payload_length = int.from_bytes(buffer[5:7], "little")
        if payload_length > self.max_payload or payload_length > HARD_MAX_PAYLOAD:
            return -1
        return FRAME_OVERHEAD + payload_length if len(buffer) >= FRAME_OVERHEAD + payload_length else None

    def validate(self, frame: bytes) -> bool:
        if len(frame) < FRAME_OVERHEAD or frame[:2] != SOF or frame[2] != VERSION:
            return False
        if frame[3] == 255 or frame[4] != 0:
            return False
        payload_length = int.from_bytes(frame[5:7], "little")
        if len(frame) != FRAME_OVERHEAD + payload_length:
            return False
        if crc16_ccitt_false(frame[2:-2]) != int.from_bytes(frame[-2:], "little"):
            self.crc_errors += 1
            return False
        return True
