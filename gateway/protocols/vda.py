"""B300 VDA length-field framing.

CRC8 verification is intentionally not enabled yet because the existing gateway
did not verify it. Marker, declared length and ETX are still validated.
"""

from __future__ import annotations

from typing import Optional

from .base import FrameProtocol


class VdaProtocol(FrameProtocol):
    name = "vda"
    marker = b"\xFD"
    etx = 0xFE
    length_offset = 4
    length_size = 4
    fixed_overhead = 10
    max_payload = 750
    max_frame = fixed_overhead + max_payload

    def frame_length(self, buffer: bytearray) -> Optional[int]:
        header_end = self.length_offset + self.length_size
        if len(buffer) < header_end:
            return None

        payload_length = int.from_bytes(
            buffer[self.length_offset:header_end],
            byteorder="little",
        )
        if payload_length > self.max_payload:
            return -1

        frame_length = payload_length + self.fixed_overhead
        if frame_length > self.max_frame:
            return -1
        if len(buffer) < frame_length:
            return None
        if buffer[frame_length - 1] != self.etx:
            return -1
        return frame_length

    def validate(self, frame: bytes) -> bool:
        if (
            not super().validate(frame)
            or len(frame) < self.fixed_overhead
            or frame[0] != self.marker[0]
            or frame[-1] != self.etx
        ):
            return False

        payload_length = int.from_bytes(
            frame[
                self.length_offset:
                self.length_offset + self.length_size
            ],
            byteorder="little",
        )
        return len(frame) == payload_length + self.fixed_overhead
