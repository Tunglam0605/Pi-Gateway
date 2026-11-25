"""B300 OTA framing and automatic OTA-mode tracking.

Most OTA messages are ASCII delimiter frames ending in ``.@``. ``HA22`` is
special: it contains raw firmware bytes, so the payload may itself contain
``.@`` or ``#.``. HA22 therefore uses the declared payload length in its fixed
ASCII header and only accepts ``.@`` at the calculated end position.
"""

from __future__ import annotations

from typing import Optional

from .base import FrameProtocol, ProtocolAction


class OtaProtocol(FrameProtocol):
    name = "ota"
    marker = b"#."
    suffix = b".@"
    max_frame = 131072

    HA22_PREFIX = b"#.HA22.."
    HA22_HEADER_SIZE = 28
    HA22_OFFSET_SLICE = slice(8, 16)
    HA22_LENGTH_SLICE = slice(16, 20)
    HA22_CRC_SLICE = slice(20, 28)
    MAX_HA22_PAYLOAD = 480

    _MUTATING_COMMANDS = {
        "HMKA",
        "HA20",
        "HA21",
        "HA22",
        "START",
    }

    def __init__(self) -> None:
        self._start_sent = False
        self._start_acknowledged = False

    @staticmethod
    def _is_ascii_hex(value: bytes) -> bool:
        return bool(value) and all(
            (ord("0") <= byte <= ord("9"))
            or (ord("A") <= byte <= ord("F"))
            or (ord("a") <= byte <= ord("f"))
            for byte in value
        )

    def _ha22_frame_length(self, buffer: bytearray) -> Optional[int]:
        if len(buffer) < self.HA22_HEADER_SIZE:
            return None

        offset_field = bytes(buffer[self.HA22_OFFSET_SLICE])
        length_field = bytes(buffer[self.HA22_LENGTH_SLICE])
        crc_field = bytes(buffer[self.HA22_CRC_SLICE])
        if not (
            self._is_ascii_hex(offset_field)
            and self._is_ascii_hex(length_field)
            and self._is_ascii_hex(crc_field)
        ):
            return -1

        payload_length = int(length_field, 16)
        if payload_length > self.MAX_HA22_PAYLOAD:
            return -1

        frame_length = self.HA22_HEADER_SIZE + payload_length + len(self.suffix)
        if frame_length > self.max_frame:
            return -1
        if len(buffer) < frame_length:
            return None

        suffix_start = frame_length - len(self.suffix)
        if bytes(buffer[suffix_start:frame_length]) != self.suffix:
            return -1
        return frame_length

    def frame_length(self, buffer: bytearray) -> Optional[int]:
        raw = bytes(buffer)

        # Do not classify a fragmented ``#.HA22..`` prefix as a normal
        # delimiter frame before enough bytes arrive to distinguish it.
        if len(buffer) < len(self.HA22_PREFIX) and self.HA22_PREFIX.startswith(raw):
            return None

        if buffer.startswith(self.HA22_PREFIX):
            return self._ha22_frame_length(buffer)

        end = buffer.find(self.suffix, len(self.marker))
        if end < 0:
            return -1 if len(buffer) > self.max_frame else None
        return end + len(self.suffix)

    def validate(self, frame: bytes) -> bool:
        if not (
            super().validate(frame)
            and frame.startswith(self.marker)
        ):
            return False

        if frame.startswith(self.HA22_PREFIX):
            return self._ha22_frame_length(bytearray(frame)) == len(frame)

        return frame.endswith(self.suffix)

    @staticmethod
    def _fields(frame: bytes) -> list[str]:
        if not (
            frame.startswith(OtaProtocol.marker)
            and frame.endswith(OtaProtocol.suffix)
        ):
            return []
        payload = frame[2:-2].decode("ascii", errors="replace")
        return payload.split(".")

    def on_tx(self, frame: bytes) -> ProtocolAction:
        fields = self._fields(frame)
        command = fields[0].upper() if fields else ""
        if command == "START":
            self._start_sent = True
            self._start_acknowledged = False
        if command in self._MUTATING_COMMANDS:
            return ProtocolAction(activate_mode="ota")
        return ProtocolAction()

    def on_rx(self, frame: bytes) -> ProtocolAction:
        fields = self._fields(frame)
        if not fields:
            return ProtocolAction()

        command = fields[0].upper()
        status = fields[1].upper() if len(fields) > 1 else ""

        if command == "START" and status == "OK" and self._start_sent:
            self._start_acknowledged = True
            return ProtocolAction()

        if (
            command == "INFO"
            and status == "OK"
            and len(fields) > 2
            and fields[2].upper() == "APP"
            and self._start_acknowledged
        ):
            self._start_sent = False
            self._start_acknowledged = False
            return ProtocolAction(release_mode="ota")

        return ProtocolAction()
