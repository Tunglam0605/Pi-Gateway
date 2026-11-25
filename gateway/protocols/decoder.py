"""Generic incremental decoders driven by protocol modules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from .base import FrameProtocol


@dataclass(frozen=True)
class DecodedFrame:
    channel: str
    frame: bytes


def _partial_marker_tail(buffer: bytearray, markers: Iterable[bytes]) -> bytes:
    raw = bytes(buffer)
    keep = 0
    for marker in markers:
        maximum = min(len(raw), max(0, len(marker) - 1))
        for size in range(maximum, 0, -1):
            if raw.endswith(marker[:size]):
                keep = max(keep, size)
                break
    return raw[-keep:] if keep else b""


class StreamDecoder:
    """Decode one known protocol from one virtual serial byte stream."""

    def __init__(self, protocol: FrameProtocol) -> None:
        self.protocol = protocol
        self.buffer = bytearray()

    def feed(self, data: bytes) -> list[bytes]:
        self.buffer.extend(data)
        frames: list[bytes] = []

        while self.buffer:
            start = self.buffer.find(self.protocol.marker)
            if start < 0:
                self.buffer[:] = _partial_marker_tail(
                    self.buffer, (self.protocol.marker,)
                )
                break
            if start:
                del self.buffer[:start]

            length = self.protocol.frame_length(self.buffer)
            if length is None:
                break
            if length <= 0 or length > self.protocol.max_frame:
                del self.buffer[0]
                continue

            frame = bytes(self.buffer[:length])
            if not self.protocol.validate(frame):
                del self.buffer[0]
                continue

            del self.buffer[:length]
            frames.append(frame)

        if len(self.buffer) > self.protocol.max_frame:
            self.buffer.clear()
        return frames


class MultiplexedDecoder:
    """Demultiplex multiple protocols sharing one physical UART stream."""

    def __init__(
        self,
        channel_protocols: Iterable[tuple[str, FrameProtocol]],
    ) -> None:
        self.channel_protocols = tuple(channel_protocols)
        if not self.channel_protocols:
            raise ValueError("at least one protocol is required")
        self.buffer = bytearray()
        self.max_buffer = max(
            protocol.max_frame
            for _channel, protocol in self.channel_protocols
        )

    def feed(self, data: bytes) -> list[DecodedFrame]:
        self.buffer.extend(data)
        decoded: list[DecodedFrame] = []

        while self.buffer:
            candidates = [
                (self.buffer.find(protocol.marker), index, channel, protocol)
                for index, (channel, protocol)
                in enumerate(self.channel_protocols)
            ]
            candidates = [item for item in candidates if item[0] >= 0]
            if not candidates:
                self.buffer[:] = _partial_marker_tail(
                    self.buffer,
                    (
                        protocol.marker
                        for _channel, protocol in self.channel_protocols
                    ),
                )
                break

            start, _index, channel, protocol = min(
                candidates, key=lambda item: (item[0], item[1])
            )
            if start:
                del self.buffer[:start]

            length = protocol.frame_length(self.buffer)
            if length is None:
                break
            if length <= 0 or length > protocol.max_frame:
                del self.buffer[0]
                continue

            frame = bytes(self.buffer[:length])
            if not protocol.validate(frame):
                del self.buffer[0]
                continue

            del self.buffer[:length]
            decoded.append(DecodedFrame(channel, frame))

        if len(self.buffer) > self.max_buffer:
            self.buffer.clear()
        return decoded
