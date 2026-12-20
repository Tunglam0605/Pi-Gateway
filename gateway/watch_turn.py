"""Per-link request/reply turns for half-duplex B300 MUX gateways."""
import asyncio
from dataclasses import dataclass
from time import monotonic

SERVICE_MAX_PAYLOAD = 432


def crc8(data):
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ (7 if crc & 128 else 0)) & 255
    return crc

from tools.laser_ota.laser_ota import CHUNK, parse_frame

from .protocols.base import FrameProtocol
from .protocols.decoder import StreamDecoder
from .protocols.vda import VdaProtocol
from .transports.mux_v1 import segment_payload


class WatchProtocol(FrameProtocol):
    marker = b"BW"
    max_frame = 480

    def frame_length(self, buffer):
        if len(buffer) < 4:
            return None
        size = int.from_bytes(buffer[2:4], "little")
        if not 5 <= size <= self.max_frame - 4:
            return -1
        return size + 4 if len(buffer) >= size + 4 else None


class VdaTurnProtocol(VdaProtocol):
    # STM32 VDA RX/TX buffers are 1024/2048 bytes.
    max_payload = 2048 - VdaProtocol.fixed_overhead
    max_frame = 2048


class ServiceTurnProtocol(FrameProtocol):
    marker = b"\xfd"
    max_frame = SERVICE_MAX_PAYLOAD + 18

    def frame_length(self, buffer):
        if len(buffer) < 8:
            return None
        size = int.from_bytes(buffer[4:8], "little")
        if size > SERVICE_MAX_PAYLOAD:
            return -1
        return size + 18 if len(buffer) >= size + 18 else None

    def validate(self, frame):
        return frame[-1] == 254 and frame[-2] == crc8(frame[:-2])


class LaserOtaTurnProtocol(FrameProtocol):
    marker = b"L"
    max_frame = CHUNK + 16

    def frame_length(self, buffer):
        if len(buffer) < 3:
            return None
        if buffer[1:3] == b"7\x01":
            return 22 if len(buffer) >= 22 else None
        if buffer[1:3] != b"8\x01":
            return -1
        if len(buffer) < 14:
            return None
        size = int.from_bytes(buffer[12:14], "little")
        if size > CHUNK:
            return -1
        return size + 16 if len(buffer) >= size + 16 else None

    def validate(self, frame):
        try:
            parse_frame(frame)
        except ValueError:
            return False
        return True


class ChannelTurns:
    """A framing profile is optional. The default unit is one MUX envelope."""
    def __init__(self, config):
        profile = config.turn_profile
        self.profile = profile
        self.channel_id = config.channel_id
        self.timeout = config.turn_timeout_ms / 1000
        protocol = {"watch": WatchProtocol, "vda": VdaTurnProtocol,
                    "service": ServiceTurnProtocol, "laser_ota": LaserOtaTurnProtocol}.get(profile)
        self.requests = StreamDecoder(protocol()) if protocol else None
        self.responses = StreamDecoder(protocol()) if protocol else None
        self.key_slice = slice(4, 8) if profile == "watch" else slice(1, 4)
        self.completed = 0
        self.timed_out = 0

    def split_requests(self, data, max_payload):
        if self.requests is None:
            return segment_payload(data, max_payload)
        return self.requests.feed(data)

    def key(self, frame, *, request=False):
        if self.profile == "service":
            return frame[1:4], frame[8:16]
        if self.profile == "laser_ota":
            protocol, kind, token, offset, _ = parse_frame(frame)
            if request:
                kind = 0x83 if protocol == "L8" and kind == 3 else 0x80
            return protocol, kind, token, offset
        return frame[self.key_slice] if self.requests else None

    def matches(self, payload, key):
        if self.responses is None:
            return True
        return any(self.key(frame) == key for frame in self.responses.feed(payload))

    def reset(self):
        if self.requests:
            self.requests.buffer.clear()
            self.responses.buffer.clear()


@dataclass
class Exchange:
    channel: ChannelTurns
    key: object
    done: asyncio.Event
    last_rx: float = 0.0


class MuxTurns:
    """The TX worker owns the active exchange. Physical RX stays independent."""
    # Allow a reply already arriving over USB to finish, but bound corrupt input.
    rx_gap = 0.040
    rx_extension = 0.160

    def __init__(self):
        self.active = None

    def reset(self):
        if self.active:
            self.active.done.set()
            self.active = None

    def on_rx_bytes(self):
        if self.active:
            self.active.last_rx = monotonic()

    def on_payload(self, channel_id, payload):
        active = self.active
        if active and not active.done.is_set() and active.channel.channel_id == channel_id:
            if active.channel.matches(payload, active.key):
                active.channel.completed += 1
                active.done.set()

    async def exchange(self, write, channel, key, envelopes):
        active = Exchange(channel, key, asyncio.Event())
        if channel.responses:
            channel.responses.buffer.clear()
        self.active = active  # The reply can arrive before write/flush returns.
        try:
            await write(envelopes)
            first_deadline = monotonic() + channel.timeout
            while not active.done.is_set():
                deadline = min(first_deadline + self.rx_extension,
                               max(first_deadline, active.last_rx + self.rx_gap))
                remaining = deadline - monotonic()
                if remaining <= 0:
                    channel.timed_out += 1
                    return
                try:
                    await asyncio.wait_for(active.done.wait(), remaining)
                except asyncio.TimeoutError:
                    pass  # Re-evaluate RX progress since the wait began.
        finally:
            self.active = None

