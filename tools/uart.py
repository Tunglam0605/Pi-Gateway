#!/usr/bin/env python3
"""Serial OTA test client for the B300 STM32 application and bootloader.

Examples:
  python uart.py --port COM3 --info
  python uart.py --port COM3 --image app.hex --yes
  python uart.py --port /dev/serial0 --baud 230400 --image app.bin --yes

Requires: pip install pyserial
"""

import argparse
import re
import pathlib
import sys
import time
import zlib


APP_BASE_ADDRESS = 0x08010000
APP_FLASH_END_ADDRESS = 0x08080000
DEFAULT_BAUDRATE = 230400
MAX_CHUNK_SIZE = 480
# 28 header + 448 data + 2 trailer fits a single 480-byte MUX payload.
DEFAULT_CHUNK_SIZE = 448
CHUNK_ACK_TIMEOUT_SECONDS = 0.7
CHUNK_RETRIES = 2
CHUNK_BUDGET_SECONDS = 2.4  # Bootloader v6.5 resets after 3 s of inactivity.
DEFAULT_GATEWAY_PTY = "/run/b300/tty-ota"


class OtaProtocolError(RuntimeError):
    pass


class OtaTimeout(OtaProtocolError):
    pass


class OtaRejected(OtaProtocolError):
    pass


def parse_info_frame(frame: bytes) -> dict:
    fields = frame.decode("ascii", errors="replace").strip("#.@").split(".")
    if len(fields) < 8 or fields[:2] != ["INFO", "OK"]:
        raise OtaProtocolError("invalid INFO response")
    try:
        return {
            "mode": fields[2], "board": fields[3],
            "firmware": int(fields[4], 16), "protocol": int(fields[5], 16),
            "app_base": int(fields[6], 16), "flags": int(fields[7], 16),
            "raw": frame.decode("ascii", errors="replace"),
        }
    except ValueError as error:
        raise OtaProtocolError("invalid hexadecimal field in INFO response") from error


def parse_update_check_frame(frame: bytes) -> dict:
    fields = frame.decode("ascii", errors="strict").strip("#.@").split(".")
    if len(fields) != 3 or fields[0] != "OTACHECK":
        raise OtaProtocolError("invalid OTACHECK request")
    try:
        return {"board": fields[1], "firmware": int(fields[2], 16), "raw": frame.decode("ascii")}
    except ValueError as error:
        raise OtaProtocolError("invalid OTACHECK version") from error


def extract_manifest(image: bytes) -> dict:
    match = re.search(rb"TLAMANIFEST\|[^\x00\r\n]+", image)
    if match is None:
        raise OtaProtocolError("firmware has no TLAMANIFEST; safe OTA is blocked")
    manifest = {}
    for field in match.group(0).decode("ascii", errors="strict").split("|")[1:]:
        if "=" in field:
            key, value = field.split("=", 1)
            manifest[key] = value
    required = ("BOARD", "ROLE", "VER", "PROTO", "MINBL", "BASE")
    missing = [key for key in required if not manifest.get(key)]
    if missing:
        raise OtaProtocolError("manifest missing: " + ", ".join(missing))
    if manifest["ROLE"] != "APP":
        raise OtaProtocolError("manifest ROLE is not APP")
    try:
        manifest["version_value"] = int(manifest["VER"], 16)
        manifest["protocol_value"] = int(manifest["PROTO"], 16)
        manifest["minimum_bootloader_value"] = int(manifest["MINBL"], 16)
        manifest["base_value"] = int(manifest["BASE"], 16)
    except ValueError as error:
        raise OtaProtocolError("manifest has invalid hexadecimal value") from error
    if manifest["base_value"] != APP_BASE_ADDRESS:
        raise OtaProtocolError(
            f"manifest BASE is 0x{manifest['base_value']:08X}; expected 0x{APP_BASE_ADDRESS:08X}"
        )
    return manifest


def validate_application_target(manifest: dict, device: dict) -> None:
    if device.get("mode") not in ("APP", "BOOT"):
        raise OtaProtocolError("target INFO mode is neither APP nor BOOT")
    if device.get("board") != manifest["BOARD"]:
        raise OtaProtocolError(f"board mismatch: firmware={manifest['BOARD']}, target={device.get('board')}")
    if device.get("app_base") != manifest["base_value"]:
        raise OtaProtocolError("application base mismatch")


def validate_bootloader_target(manifest: dict, device: dict) -> list[str]:
    if device.get("mode") != "BOOT":
        raise OtaProtocolError("target did not enter bootloader")
    if device.get("board") != manifest["BOARD"]:
        raise OtaProtocolError(f"bootloader board mismatch: firmware={manifest['BOARD']}, target={device.get('board')}")
    if device.get("app_base") != manifest["base_value"]:
        raise OtaProtocolError("bootloader application base mismatch")
    if device.get("protocol") != manifest["protocol_value"]:
        raise OtaProtocolError(
            f"protocol mismatch: bootloader={device['protocol']:08X}, firmware={manifest['protocol_value']:08X}"
        )
    if device.get("firmware", 0) < manifest["minimum_bootloader_value"]:
        return [
            f"warning: bootloader={device['firmware']:08X} is below recommended MINBL="
            f"{manifest['minimum_bootloader_value']:08X}; OTA is allowed"
        ]
    return []


def parse_intel_hex(path: pathlib.Path, app_base: int) -> bytes:
    memory = {}
    upper_address = 0

    for line_number, line in enumerate(path.read_text(encoding="ascii").splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        if not line.startswith(":"):
            raise OtaProtocolError(f"HEX line {line_number}: missing ':'")

        try:
            record = bytes.fromhex(line[1:])
        except ValueError as error:
            raise OtaProtocolError(f"HEX line {line_number}: invalid hexadecimal data") from error

        if len(record) < 5 or record[0] + 5 != len(record):
            raise OtaProtocolError(f"HEX line {line_number}: invalid record length")
        if sum(record) & 0xFF:
            raise OtaProtocolError(f"HEX line {line_number}: checksum mismatch")

        length = record[0]
        address = (record[1] << 8) | record[2]
        record_type = record[3]
        payload = record[4:4 + length]

        if record_type == 0x00:
            absolute_address = upper_address + address
            absolute_end = absolute_address + len(payload)
            if payload and (absolute_address < app_base or absolute_end > APP_FLASH_END_ADDRESS):
                raise OtaProtocolError(
                    f"HEX line {line_number}: data range 0x{absolute_address:08X}.."
                    f"0x{absolute_end - 1:08X} is outside application region "
                    f"0x{app_base:08X}..0x{APP_FLASH_END_ADDRESS - 1:08X}"
                )
            for offset, value in enumerate(payload):
                memory[absolute_address + offset] = value
        elif record_type == 0x01:
            break
        elif record_type == 0x04:
            if length != 2:
                raise OtaProtocolError(f"HEX line {line_number}: invalid extended address")
            upper_address = ((payload[0] << 8) | payload[1]) << 16

    if not memory:
        raise OtaProtocolError("HEX image has no data records")

    first_address = min(memory)
    last_address = max(memory)
    if first_address != app_base:
        raise OtaProtocolError(
            f"image starts at 0x{first_address:08X}; expected application base 0x{app_base:08X}"
        )

    return bytes(memory.get(address, 0xFF) for address in range(first_address, last_address + 1))


def load_image(path: pathlib.Path, app_base: int) -> bytes:
    if path.suffix.lower() in (".hex", ".ihx"):
        return parse_intel_hex(path, app_base)
    return path.read_bytes()


def split_chunks(image: bytes, chunk_size: int):
    """Split the binary application image into raw HA22 payloads."""
    offset = 0
    while offset < len(image):
        end = min(offset + chunk_size, len(image))
        yield offset, image[offset:end]
        offset = end


class B300OtaClient:
    def __init__(self, serial_port, verbose: bool):
        self.serial = serial_port
        self.verbose = verbose
        self.rx = bytearray()

    def log(self, direction: str, frame: bytes) -> None:
        if self.verbose:
            print(f"{direction} {frame.decode('ascii', errors='replace')}")

    def send(self, frame: bytes) -> None:
        self.log("TX", frame)
        self.serial.write(frame)
        self.serial.flush()

    def _take_frame(self):
        while True:
            start = self.rx.find(b"#.")
            if start > 0:
                del self.rx[:start]
            elif start < 0:
                if len(self.rx) > 4096:
                    self.rx.clear()
                return None

            # A truncated ASCII reply must not consume the next ACK or FAIL.
            end = self.rx.find(b".@", 2)
            next_start = self.rx.find(b"#.", 2)
            if next_start >= 0 and (end < 0 or next_start < end):
                del self.rx[:next_start]
                continue
            if end < 0:
                if len(self.rx) > 4096:
                    self.rx[:] = self.rx[-1:]
                return None
            if not ord("A") <= self.rx[2] <= ord("Z"):
                del self.rx[:end + 2]
                continue
            frame = bytes(self.rx[:end + 2])
            del self.rx[:end + 2]
            self.log("RX", frame)
            return frame

    def poll_frame(self):
        """Return one unsolicited STM32 frame, including PTY-lagged bytes."""
        waiting = self.serial.in_waiting
        if waiting:
            self.rx.extend(self.serial.read(waiting))
        else:
            # Some PTY/pyserial combinations can briefly report zero
            # in_waiting after a failed OTA although a newly generated
            # bootloader OTACHECK is readable.  One timeout-bounded byte read
            # keeps recovery autonomous instead of requiring a UI reconnect.
            data = self.serial.read(1)
            if data:
                self.rx.extend(data)
        return self._take_frame()

    def reset_receive_state(self) -> None:
        """Discard stale RX bytes after a failed OTA transaction.

        This resets only the Pi client's receive state. It never sends a
        reset command to STM32; the bootloader can issue its next OTACHECK.
        """
        self.rx.clear()
        reset_input_buffer = getattr(self.serial, "reset_input_buffer", None)
        if callable(reset_input_buffer):
            reset_input_buffer()

    def receive_frame(self, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frame = self.poll_frame()
            if frame is not None:
                return frame

            data = self.serial.read(1)
            if data:
                self.rx.extend(data)
            frame = self._take_frame()
            if frame is not None:
                return frame

        raise OtaTimeout("timeout waiting for STM32 response")

    def _response(self, timeout: float, in_transfer: bool = True) -> bytes:
        response = self.receive_frame(timeout)
        if b".FAIL." in response:
            raise OtaRejected(response[:128].decode("ascii", errors="replace"))
        if in_transfer and response.startswith(b"#.OTACHECK."):
            raise OtaRejected("STM32 restarted OTA session (OTACHECK)")
        return response

    def request(self, frame: bytes, expected_prefix: bytes, timeout: float = 3.0) -> bytes:
        self.send(frame)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = self._response(deadline - time.monotonic(), in_transfer=expected_prefix.startswith((b"#.HA21.", b"#.START.")))
            if response.startswith(expected_prefix):
                return response
        raise OtaTimeout(f"did not receive expected response {expected_prefix!r}")

    def _send_chunk(self, frame, offset, length, crc, retries, report):
        deadline = time.monotonic() + CHUNK_BUDGET_SECONDS
        expected = f"#.HA22.OK.{offset:08X}.{length:04X}.{crc:08X}.{offset + length:08X}.@".encode()
        for attempt in range(retries + 1):
            if time.monotonic() >= deadline:
                break
            self.send(frame)
            if attempt:
                report(f"HA22 retry {attempt}/{retries} offset=0x{offset:08X}")
            until = min(deadline, time.monotonic() + (CHUNK_ACK_TIMEOUT_SECONDS if retries else 2.0))
            while (remaining := until - time.monotonic()) > 0:
                try:
                    reply = self._response(remaining)
                except OtaTimeout:
                    break
                if reply.upper() == expected:
                    return
                if reply.startswith(b"#.HA22.OK."):
                    # An ACK for a previously completed chunk may follow a retry.
                    old = re.fullmatch(rb"#\.HA22\.OK\.([0-9A-Fa-f]{8})\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{8}\.[0-9A-Fa-f]{8}\.@", reply)
                    if old and int(old[1], 16) < offset:
                        continue
                    raise OtaRejected(f"invalid HA22 ACK at 0x{offset:08X}: {reply[:96]!r}")
        raise OtaTimeout(f"HA22 ACK timeout offset=0x{offset:08X}, length={length}")

    def info(self) -> bytes:
        return self.request(b"#.INFO.@", b"#.INFO.OK.")

    def wait_for_bootloader(self, timeout: float) -> bytes:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                response = self.info()
            except OtaRejected:
                raise
            except OtaProtocolError:
                time.sleep(0.2)
                continue
            if b".BOOT." in response:
                return response
            time.sleep(0.2)
        raise OtaProtocolError("bootloader did not answer INFO")

    def enter_bootloader(self, timeout: float) -> bytes:
        response = self.info()
        if b".BOOT." in response:
            return response
        if b".APP." not in response:
            raise OtaProtocolError("INFO response is neither application nor bootloader")

        self.request(b"#.HMKA.@", b"#.HMKA.OK.")
        time.sleep(0.3)
        return self.wait_for_bootloader(timeout)

    def upload(self, image: bytes, chunk_size: int, boot_timeout: float, manifest: dict, progress=None) -> None:
        def report(message: str) -> None:
            if progress is not None:
                progress(message)

        boot_info = parse_info_frame(self.enter_bootloader(boot_timeout))
        for warning in validate_bootloader_target(manifest, boot_info):
            report(warning)
        image_crc = zlib.crc32(image) & 0xFFFFFFFF
        chunks = list(split_chunks(image, chunk_size))
        # Only the verified F407 v6.5 protocol supports replay in this client.
        retries = CHUNK_RETRIES if (boot_info["board"], boot_info["firmware"], boot_info["protocol"]) == (
            "B300_F407ZE", 0x00060500, 0x00030000
        ) else 0

        report("Bootloader ready; starting OTA session")
        self.request(b"#.HA20..@", b"#.HA20.OK.")
        init = f"#.HA21..{len(image):08X}{image_crc:08X}.@".encode("ascii")
        self.request(init, b"#.HA21.OK.", timeout=20.0)

        for number, (offset, data) in enumerate(chunks, 1):
            chunk_crc = zlib.crc32(data) & 0xFFFFFFFF
            header = f"#.HA22..{offset:08X}{len(data):04X}{chunk_crc:08X}".encode("ascii")
            frame = header + data + b".@"
            try:
                self._send_chunk(frame, offset, len(data), chunk_crc, retries, report)
            except OtaRejected as error:
                raise OtaRejected(f"HA22 {number}/{len(chunks)} offset=0x{offset:08X}: {error}") from error
            report(f"chunk {number}/{len(chunks)}: offset=0x{offset:08X}, size={len(data)}")

        self.request(b"#.START..@", b"#.START.OK.", timeout=20.0)
        report("OTA complete: bootloader accepted the image and will jump to application.")


def main() -> int:
    parser = argparse.ArgumentParser(description="B300 STM32 UART OTA test client")
    parser.add_argument("--port", required=True, help="serial port, for example COM3 or /dev/serial0")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUDRATE)
    parser.add_argument("--image", type=pathlib.Path, help="Keil Intel HEX or raw BIN application image")
    parser.add_argument("--app-base", type=lambda value: int(value, 0), default=APP_BASE_ADDRESS)
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    parser.add_argument("--boot-timeout", type=float, default=8.0)
    parser.add_argument("--info", action="store_true", help="query INFO only; do not reset or upload")
    parser.add_argument("--yes", action="store_true", help="confirm erase and OTA upload")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    if args.chunk_size < 1 or args.chunk_size > MAX_CHUNK_SIZE:
        parser.error(f"--chunk-size must be between 1 and {MAX_CHUNK_SIZE}")
    if not args.info and args.image is None:
        parser.error("--image is required unless --info is used")
    if args.image is not None and not args.yes:
        parser.error("--yes is required because HA21 erases the application flash")
    if (
        args.port != DEFAULT_GATEWAY_PTY
        and pathlib.Path(DEFAULT_GATEWAY_PTY).exists()
    ):
        parser.error(
            "gatewayd owns the physical UART; use /run/b300/tty-ota or stop gatewayd first"
        )

    try:
        import serial
    except ImportError:
        print("Missing dependency: install pyserial with 'pip install pyserial'", file=sys.stderr)
        return 2

    try:
        options = dict(
            port=args.port,
            baudrate=args.baud,
            timeout=0.05,
            write_timeout=2.0,
        )
        try:
            serial_port = serial.Serial(exclusive=True, **options)
        except TypeError:
            serial_port = serial.Serial(**options)
        with serial_port:
            client = B300OtaClient(serial_port, verbose=not args.quiet)
            if args.info:
                print(client.info().decode("ascii", errors="replace"))
                return 0

            image = load_image(args.image, args.app_base)
            manifest = extract_manifest(image)
            validate_application_target(manifest, parse_info_frame(client.info()))
            print(f"image={args.image}, size={len(image)}, crc32={zlib.crc32(image) & 0xFFFFFFFF:08X}")
            client.upload(image, args.chunk_size, args.boot_timeout, manifest)
    except (OSError, OtaProtocolError) as error:
        print(f"OTA failed: {error}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
