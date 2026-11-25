#!/usr/bin/env python3
"""Generate a static gateway channel from a development-time YAML manifest.

The manifest is deliberately *not* loaded by gatewayd.  It lets developers
create the repetitive protocol module, unit test, registry entry, YAML channel
entry and documentation, while the running gateway keeps its explicit static
registry and protocol code.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from dataclasses import dataclass
from typing import Any

import yaml


NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


@dataclass(frozen=True)
class ChannelSpec:
    name: str
    virtual_port: str
    priority: int
    blocked_by: tuple[str, ...]
    marker: bytes
    suffix: bytes
    max_frame: int
    rx_frames: tuple[dict[str, str], ...]
    tx_frames: tuple[dict[str, str], ...]

    @property
    def class_name(self) -> str:
        return "".join(piece.capitalize() for piece in self.name.split("_")) + "Protocol"


def _as_ascii(value: Any, field: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{field} must be a non-empty string")
    try:
        return value.encode("ascii")
    except UnicodeEncodeError as error:
        raise ValueError(f"{field} must contain ASCII wire bytes") from error


def _frames(value: Any, direction: str) -> tuple[dict[str, str], ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ValueError(f"frames.{direction} must be a list")
    result: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            raise ValueError(f"frames.{direction} entries need a string name")
        example = item.get("example", "")
        if not isinstance(example, str):
            raise ValueError(f"frames.{direction}.{item['name']}.example must be a string")
        result.append({"name": item["name"], "example": example})
    return tuple(result)


def load_spec(path: pathlib.Path) -> ChannelSpec:
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("manifest root must be a mapping")
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ValueError("name must match [a-z][a-z0-9_]*")
    channel = raw.get("channel")
    protocol = raw.get("protocol")
    frames = raw.get("frames", {})
    if not isinstance(channel, dict) or not isinstance(protocol, dict) or not isinstance(frames, dict):
        raise ValueError("channel, protocol and frames must be mappings")
    if protocol.get("framing") != "delimiter":
        raise ValueError("only protocol.framing: delimiter is generated automatically; write binary/CRC protocols manually")
    virtual_port = channel.get("virtual_port")
    if not isinstance(virtual_port, str) or "/" in virtual_port or not virtual_port:
        raise ValueError("channel.virtual_port must be one PTY file name")
    priority = channel.get("priority")
    if not isinstance(priority, int) or not 0 <= priority <= 255:
        raise ValueError("channel.priority must be an integer in 0..255")
    blocked_by = channel.get("blocked_by", [])
    if not isinstance(blocked_by, list) or not all(isinstance(value, str) for value in blocked_by):
        raise ValueError("channel.blocked_by must be a list of mode names")
    marker = _as_ascii(protocol.get("marker"), "protocol.marker")
    suffix = _as_ascii(protocol.get("suffix"), "protocol.suffix")
    max_frame = protocol.get("max_frame")
    if not isinstance(max_frame, int) or not len(marker) + len(suffix) < max_frame <= 131072:
        raise ValueError("protocol.max_frame must be > marker+suffix and <= 131072")
    return ChannelSpec(name, virtual_port, priority, tuple(blocked_by), marker, suffix, max_frame,
                       _frames(frames.get("rx"), "rx"), _frames(frames.get("tx"), "tx"))


def _literal(value: bytes) -> str:
    return repr(value)


def protocol_source(spec: ChannelSpec) -> str:
    catalog = json.dumps({"rx": spec.rx_frames, "tx": spec.tx_frames}, indent=4, ensure_ascii=True)
    return f'''"""Generated delimiter protocol: {spec.name}.

Edit protocol-specific validation only after a verified wire specification.
"""

from __future__ import annotations

from .base import FrameProtocol


class {spec.class_name}(FrameProtocol):
    name = {spec.name!r}
    marker = {_literal(spec.marker)}
    suffix = {_literal(spec.suffix)}
    max_frame = {spec.max_frame}
    frame_catalog = {catalog}

    def frame_length(self, buffer: bytearray) -> int | None:
        end = buffer.find(self.suffix, len(self.marker))
        if end < 0:
            return -1 if len(buffer) > self.max_frame else None
        return end + len(self.suffix)

    def validate(self, frame: bytes) -> bool:
        return (
            super().validate(frame)
            and frame.startswith(self.marker)
            and frame.endswith(self.suffix)
        )
'''


def test_source(spec: ChannelSpec) -> str:
    good = spec.marker + b"PING" + spec.suffix
    return f'''import unittest

from gateway.protocols.{spec.name} import {spec.class_name}


class {spec.class_name}Tests(unittest.TestCase):
    def test_complete_and_fragmented_delimiter_frame(self):
        protocol = {spec.class_name}()
        frame = {_literal(good)}
        self.assertIsNone(protocol.frame_length(bytearray(frame[:-1])))
        self.assertEqual(protocol.frame_length(bytearray(frame)), len(frame))
        self.assertTrue(protocol.validate(frame))

    def test_overlong_partial_frame_is_rejected(self):
        protocol = {spec.class_name}()
        self.assertEqual(protocol.frame_length(bytearray(protocol.marker + b"x" * protocol.max_frame)), -1)
'''


def doc_source(spec: ChannelSpec) -> str:
    def rows(frames: tuple[dict[str, str], ...]) -> str:
        return "\n".join(f"| `{item['name']}` | `{item['example']}` |" for item in frames) or "| _Chưa khai báo_ | |"
    return f'''# Channel `{spec.name}` (generated)

| Thuộc tính | Giá trị |
|---|---|
| PTY | `/run/b300/{spec.virtual_port}` |
| Protocol | `{spec.name}` |
| Priority | `{spec.priority}` |
| Bị chặn bởi mode | `{', '.join(spec.blocked_by) or 'không có'}` |
| Framing | delimiter, marker `{spec.marker.decode('ascii')}`, suffix `{spec.suffix.decode('ascii')}` |

## Frame RX

| Tên | Ví dụ |
|---|---|
{rows(spec.rx_frames)}

## Frame TX

| Tên | Ví dụ |
|---|---|
{rows(spec.tx_frames)}

`frame_catalog` chỉ là catalogue cho developer. Client vẫn chịu trách nhiệm tạo
payload hợp lệ; hãy bổ sung validation/test khi wire specification rõ hơn.
'''


def _replace_anchor(path: pathlib.Path, anchor: str, addition: str) -> None:
    text = path.read_text(encoding="utf-8")
    if addition in text:
        return
    if anchor not in text:
        raise ValueError(f"missing generator anchor {anchor!r} in {path}")
    path.write_text(text.replace(anchor, addition + "\n" + anchor), encoding="utf-8")


def generate(root: pathlib.Path, spec: ChannelSpec, dry_run: bool) -> list[pathlib.Path]:
    base = root / "software" / "raspberry-pi-gateway"
    paths = [
        base / "gateway" / "protocols" / f"{spec.name}.py",
        base / "tests" / f"test_gateway_{spec.name}.py",
        base / "docs" / "generated-channels" / f"{spec.name}.md",
    ]
    registry = base / "gateway" / "protocols" / "registry.py"
    gateway_yaml = base / "gateway.yaml"
    existing = [path for path in paths if path.exists()]
    if existing:
        raise ValueError("refusing to overwrite: " + ", ".join(str(path) for path in existing))
    if dry_run:
        return paths + [registry, gateway_yaml]
    paths[0].write_text(protocol_source(spec), encoding="utf-8")
    paths[1].write_text(test_source(spec), encoding="utf-8")
    paths[2].parent.mkdir(parents=True, exist_ok=True)
    paths[2].write_text(doc_source(spec), encoding="utf-8")
    _replace_anchor(registry, "# CHANNEL-GENERATOR: imports", f"from .{spec.name} import {spec.class_name}")
    _replace_anchor(registry, "# CHANNEL-GENERATOR: entries", f"    {spec.class_name}.name: {spec.class_name},")
    blocked = "" if not spec.blocked_by else "\n    blocked_by: [" + ", ".join(spec.blocked_by) + "]"
    yaml_entry = (f"  {spec.name}:\n    virtual_port: {spec.virtual_port}\n"
                  f"    protocol: {spec.name}\n    priority: {spec.priority}{blocked}\n")
    _replace_anchor(gateway_yaml, "  # CHANNEL-GENERATOR: channels", yaml_entry.rstrip())
    return paths + [registry, gateway_yaml]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate a static B300 gateway channel from a YAML manifest")
    parser.add_argument("manifest", type=pathlib.Path)
    parser.add_argument("--dry-run", action="store_true", help="Validate and list files without changing the repository")
    parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parents[3])
    args = parser.parse_args(argv)
    try:
        spec = load_spec(args.manifest)
        changed = generate(args.root.resolve(), spec, args.dry_run)
    except (OSError, ValueError, yaml.YAMLError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 2
    print(("Would generate:" if args.dry_run else "Generated:") + "\n" + "\n".join(str(path) for path in changed))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
