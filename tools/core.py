"""Shared OTA daemon data paths and firmware metadata helpers.

There is intentionally no terminal UI state in this module.  otad owns the
gateway OTA PTY; WebUI only reads its control socket.
"""

from __future__ import annotations

import os
import pathlib
import re
import zlib
from typing import Optional

from uart import APP_BASE_ADDRESS, DEFAULT_BAUDRATE, extract_manifest, load_image, parse_info_frame


def configured_app_home() -> pathlib.Path:
    raw = os.environ.get("B300_OTA_HOME", "").strip()
    if not raw:
        return pathlib.Path.home() / "B300_OTA"
    path = pathlib.Path(raw).expanduser()
    if not path.is_absolute():
        raise RuntimeError("B300_OTA_HOME must be an absolute path")
    return path


APP_HOME = configured_app_home()
FIRMWARE_DIR = APP_HOME / "firmware"
BACKUP_DIR = APP_HOME / "backup"
DEFAULT_VIRTUAL_PORT = "/run/b300/tty-ota"
OTAD_SOCKET = pathlib.Path("/run/b300/otad.sock")

HEX_FIELD_RE = re.compile(r"^(?:0x)?[0-9A-Fa-f]+$")


def hex_value(value: object) -> int:
    if value is None:
        return 0
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not HEX_FIELD_RE.fullmatch(text):
        raise ValueError(f"Invalid hexadecimal field: {value!r}")
    return int(text, 16)


def image_details(path: pathlib.Path) -> dict:
    image = load_image(path, APP_BASE_ADDRESS)
    manifest = extract_manifest(image)
    return {
        "path": path, "image": image, "manifest": manifest,
        "board": manifest["BOARD"], "name": manifest.get("NAME", "UNKNOWN"),
        "version": manifest["VER"], "protocol": manifest["PROTO"],
        "minimum_bootloader": manifest["MINBL"],
        "start": f"0x{APP_BASE_ADDRESS:08X}",
        "end": f"0x{APP_BASE_ADDRESS + len(image) - 1:08X}",
        "size": len(image), "crc32": f"{zlib.crc32(image) & 0xFFFFFFFF:08X}",
    }


def parse_info(frame: bytes) -> dict:
    return parse_info_frame(frame)
