"""Canonical B300 MUX Transport V1 codec.

This module deliberately treats payload as opaque bytes.  It is a physical-link
envelope, not an OTA, VDA, or application protocol implementation.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Iterable

SOF = b"\xA5\x5A"
VERSION = 1
HEADER_SIZE = 9
CRC_SIZE = 2
FRAME_OVERHEAD = HEADER_SIZE + CRC_SIZE
DEFAULT_MAX_PAYLOAD = 480
HARD_MAX_PAYLOAD = 512
# Reserved MUX channel 0 is transport control, never a client PTY.
CONTROL_CHANNEL_ID = 0
# Emitted by the Application only after it has transmitted INFO.OK.APP.
OTA_APP_READY_EVENT = b"B300.OTA.APP_READY.V1"


def crc16_ccitt_false(data: bytes) -> int:
    """CRC-16/CCITT-FALSE: poly 0x1021, init 0xffff, no reflection."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


@dataclass(frozen=True)
class MuxFrame:
    channel_id: int
    flags: int
    sequence: int
    payload: bytes


@dataclass
class MuxStats:
    rx_bytes: int = 0
    rx_frames: int = 0
    crc_errors: int = 0
    version_errors: int = 0
    flags_errors: int = 0
    length_errors: int = 0
    frame_timeouts: int = 0
    noise_bytes_dropped: int = 0
    resync_count: int = 0


def _validate_fields(channel_id: int, flags: int, payload: bytes, max_payload: int) -> None:
    if not 0 <= channel_id < 255:
        raise ValueError("channel_id must be in 0..254")
    if flags != 0:
        raise ValueError("B300 MUX V1 flags must be zero")
    if len(payload) > max_payload or len(payload) > HARD_MAX_PAYLOAD:
        raise ValueError("payload exceeds B300 MUX V1 limit")


def encode_frame(channel_id: int, sequence: int, payload: bytes, *, flags: int = 0,
                 max_payload: int = DEFAULT_MAX_PAYLOAD) -> bytes:
    """Return one complete MUX frame; payload is emitted byte-for-byte."""
    if not 0 <= sequence <= 0xFFFF:
        raise ValueError("sequence must be in 0..65535")
    payload = bytes(payload)
    _validate_fields(channel_id, flags, payload, max_payload)
    header = bytes((VERSION, channel_id, flags)) + len(payload).to_bytes(2, "little") + sequence.to_bytes(2, "little")
    crc = crc16_ccitt_false(header + payload)
    return SOF + header + payload + crc.to_bytes(2, "little")


def segment_payload(payload: bytes, max_payload: int = DEFAULT_MAX_PAYLOAD) -> Iterable[bytes]:
    """Yield ordered bounded raw-stream segments; no application framing is assumed."""
    if not 1 <= max_payload <= HARD_MAX_PAYLOAD:
        raise ValueError("max_payload must be in 1..512")
    payload = bytes(payload)
    for offset in range(0, len(payload), max_payload):
        yield payload[offset:offset + max_payload]


class B300MuxDecoder:
    """Bounded incremental MUX decoder with timeout-based partial-frame reset."""

    def __init__(self, *, max_payload: int = DEFAULT_MAX_PAYLOAD, timeout_s: float = 1.0) -> None:
        if not 1 <= max_payload <= HARD_MAX_PAYLOAD:
            raise ValueError("max_payload must be in 1..512")
        if timeout_s <= 0:
            raise ValueError("timeout_s must be positive")
        self.max_payload = max_payload
        self.timeout_s = timeout_s
        self.stats = MuxStats()
        self._buffer = bytearray()
        self._partial_since: float | None = None

    def reset(self) -> None:
        self._buffer.clear()
        self._partial_since = None

    def poll_timeout(self, now: float | None = None) -> None:
        if self._buffer and self._partial_since is not None and (monotonic() if now is None else now) - self._partial_since >= self.timeout_s:
            self.stats.frame_timeouts += 1
            self.stats.resync_count += 1
            self.reset()

    def feed(self, data: bytes, *, now: float | None = None) -> list[MuxFrame]:
        current = monotonic() if now is None else now
        self.poll_timeout(current)
        self.stats.rx_bytes += len(data)
        self._buffer.extend(data)
        frames: list[MuxFrame] = []
        while self._buffer:
            start = self._buffer.find(SOF)
            if start < 0:
                keep = b"\xA5" if self._buffer.endswith(b"\xA5") else b""
                self.stats.noise_bytes_dropped += len(self._buffer) - len(keep)
                self._buffer[:] = keep
                self._partial_since = current if keep else None
                break
            if start:
                self.stats.noise_bytes_dropped += start
                self.stats.resync_count += 1
                del self._buffer[:start]
            if len(self._buffer) < HEADER_SIZE:
                self._partial_since = self._partial_since or current
                break
            version, channel_id, flags = self._buffer[2], self._buffer[3], self._buffer[4]
            payload_length = int.from_bytes(self._buffer[5:7], "little")
            sequence = int.from_bytes(self._buffer[7:9], "little")
            if version != VERSION:
                self.stats.version_errors += 1
            elif flags != 0:
                self.stats.flags_errors += 1
            elif channel_id == 255 or payload_length > self.max_payload or payload_length > HARD_MAX_PAYLOAD:
                self.stats.length_errors += 1
            else:
                total = FRAME_OVERHEAD + payload_length
                if len(self._buffer) < total:
                    self._partial_since = self._partial_since or current
                    break
                payload = bytes(self._buffer[HEADER_SIZE:HEADER_SIZE + payload_length])
                expected = int.from_bytes(self._buffer[HEADER_SIZE + payload_length:total], "little")
                actual = crc16_ccitt_false(bytes(self._buffer[2:HEADER_SIZE]) + payload)
                if actual == expected:
                    del self._buffer[:total]
                    self._partial_since = None
                    self.stats.rx_frames += 1
                    frames.append(MuxFrame(channel_id, flags, sequence, payload))
                    continue
                self.stats.crc_errors += 1
            # Shift one byte only, preserving a possible overlapping SOF.
            del self._buffer[0]
            self._partial_since = None
            self.stats.resync_count += 1
        return frames
