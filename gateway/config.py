"""Validated configuration for the B300 virtual-serial gateway.

The daemon accepts the original compact v1 YAML and the extensible v2 YAML.
Configuration is data only: protocol implementations are selected from the
small, explicit registry in :mod:`gateway.protocols.registry`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Optional


class GatewayConfigError(ValueError):
    """Raised when gateway.yaml is invalid."""


_ID = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass(frozen=True)
class UartConfig:
    """v1-compatible view of the selected serial driver."""

    port: str
    baudrate: int = 230400
    read_size: int = 4096
    timeout: float = 0.05
    write_timeout: float = 2.0


@dataclass(frozen=True)
class RuntimeConfig:
    directory: str = "/run/b300"


@dataclass(frozen=True)
class SerialConnectionConfig:
    port: str
    baudrate: int = 230400
    data_bits: int = 8
    parity: str = "none"
    stop_bits: int = 1
    flow_control: str = "none"


@dataclass(frozen=True)
class SerialIoConfig:
    read_size: int = 4096
    read_timeout: float = 0.05
    write_timeout: float = 2.0


@dataclass(frozen=True)
class DriverConfig:
    name: str
    type: str
    enabled: bool
    label: str
    connection: SerialConnectionConfig
    io: SerialIoConfig


@dataclass(frozen=True)
class ProtocolConfig:
    name: str
    type: str
    protected: bool
    label: str
    implementation: Optional[str] = None
    marker: bytes = b""
    suffix: bytes = b""
    max_frame: int = 0


@dataclass(frozen=True)
class ChannelConfig:
    # Keep the first five fields compatible with the v1 test/API.
    name: str
    virtual_port: str
    protocol: str
    priority: int
    blocked_by: tuple[str, ...] = ()
    enabled: bool = True
    protected: bool = False
    label: str = ""
    driver: str = "stm32_uart"
    channel_id: Optional[int] = None
    turn_profile: str = "envelope"
    turn_timeout_ms: int = 120


@dataclass(frozen=True)
class GatewayConfig:
    # ``uart`` intentionally remains a compatibility view for existing tools.
    version: int
    uart: UartConfig
    runtime: RuntimeConfig
    channels: dict[str, ChannelConfig]
    drivers: dict[str, DriverConfig] = field(default_factory=dict)
    protocols: dict[str, ProtocolConfig] = field(default_factory=dict)
    source_version: int = 2

    @property
    def enabled_drivers(self) -> tuple[DriverConfig, ...]:
        return tuple(item for item in self.drivers.values() if item.enabled)

    @property
    def enabled_channels(self) -> tuple[ChannelConfig, ...]:
        return tuple(item for item in self.channels.values() if item.enabled)

    @property
    def primary_driver(self) -> DriverConfig:
        if self.drivers:
            return self.enabled_drivers[0]
        # Compatibility for manually constructed v1 GatewayConfig in callers.
        return DriverConfig(
            "stm32_uart", "serial", True, "STM32 UART",
            SerialConnectionConfig(self.uart.port, self.uart.baudrate),
            SerialIoConfig(self.uart.read_size, self.uart.timeout, self.uart.write_timeout),
        )

    def protocol_for(self, channel: ChannelConfig) -> ProtocolConfig:
        return self.protocols[channel.protocol]

    def driver_for(self, channel: ChannelConfig) -> DriverConfig:
        return self.drivers[channel.driver]

    @property
    def expected_virtual_paths(self) -> tuple[str, ...]:
        return tuple(
            str(PurePosixPath(self.runtime.directory) / channel.virtual_port)
            for channel in self.enabled_channels
        )


def _mapping(value: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise GatewayConfigError(f"{path} must be a mapping")
    return value


def _identifier(value: Any, path: str) -> str:
    parsed = str(value or "").strip()
    if not _ID.fullmatch(parsed):
        raise GatewayConfigError(f"{path} must contain only letters, digits, _ or -")
    return parsed


def _integer(value: Any, path: str, *, minimum: int = 0, maximum: Optional[int] = None) -> int:
    try:
        parsed = int(value, 0) if isinstance(value, str) else int(value)
    except (TypeError, ValueError) as error:
        raise GatewayConfigError(f"{path} must be an integer") from error
    if parsed < minimum or (maximum is not None and parsed > maximum):
        raise GatewayConfigError(f"{path} is outside the allowed range")
    return parsed


def _positive_float(value: Any, path: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as error:
        raise GatewayConfigError(f"{path} must be a number") from error
    if parsed <= 0:
        raise GatewayConfigError(f"{path} must be greater than zero")
    return parsed


def _boolean(value: Any, path: str) -> bool:
    if not isinstance(value, bool):
        raise GatewayConfigError(f"{path} must be true or false")
    return value


def _hex(value: Any, path: str) -> bytes:
    text = str(value or "").strip()
    if not text or len(text) % 2 or not re.fullmatch(r"[0-9A-Fa-f]+", text):
        raise GatewayConfigError(f"{path} must be a non-empty even-length hexadecimal string")
    return bytes.fromhex(text)


def load_raw_yaml(path: str | Path) -> dict[str, Any]:
    """Read YAML without migration; useful to the configuration editor."""
    try:
        import yaml
    except ImportError as error:  # pragma: no cover - deployment guard
        raise RuntimeError("PyYAML is required; install requirements-gateway.txt") from error
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return dict(_mapping(raw, "gateway config"))


def migrate_v1_to_v2(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Pure migration.  The daemon never writes the returned v2 document."""
    uart = _mapping(raw.get("uart"), "uart")
    runtime = _mapping(raw.get("runtime", {}), "runtime")
    channels = _mapping(raw.get("channels"), "channels")
    result: dict[str, Any] = {
        "version": 2,
        "runtime": {"directory": runtime.get("directory", "/run/b300")},
        "drivers": {"stm32_uart": {
            "type": "serial", "enabled": True, "label": "Main STM32 UART",
            "connection": {"port": uart.get("port", ""), "baudrate": uart.get("baudrate", 230400),
                           "data_bits": 8, "parity": "none", "stop_bits": 1, "flow_control": "none"},
            "io": {"read_size": uart.get("read_size", 4096), "read_timeout": uart.get("timeout", 0.05),
                   "write_timeout": uart.get("write_timeout", 2.0)},
        }},
        "protocols": {
            "ota": {"type": "builtin", "implementation": "ota", "protected": True, "label": "B300 OTA"},
            "vda": {"type": "builtin", "implementation": "vda", "protected": True, "label": "B300 VDA"},
        },
        "channels": {},
    }
    for name, item_any in channels.items():
        item = _mapping(item_any, f"channels.{name}")
        protocol = str(item.get("protocol", "")).strip()
        result["channels"][str(name)] = {
            "enabled": True, "protected": protocol in {"ota", "vda"}, "label": str(name),
            "driver": "stm32_uart", "protocol": protocol,
            "virtual_port": item.get("virtual_port", ""),
            # OTA is a protected scheduler reservation.  Older v1 documents
            # used 100; migrate them to the current protected value instead
            # of making an old file fail validation after a gateway upgrade.
            "priority": 255 if protocol == "ota" else item.get("priority", 0),
            "blocked_by": item.get("blocked_by", []),
        }
    return result


def normalize_config(raw: Mapping[str, Any]) -> dict[str, Any]:
    version = _integer(raw.get("version", 1), "version", minimum=1, maximum=2)
    if version == 1:
        return migrate_v1_to_v2(raw)
    return dict(raw)


def validate_config(normalized: Mapping[str, Any], *, source_version: int = 2) -> GatewayConfig:
    """Turn normalized v2 data into immutable runtime configuration."""
    if _integer(normalized.get("version"), "version", minimum=2, maximum=2) != 2:
        raise GatewayConfigError("normalized configuration must be version 2")
    runtime_raw = _mapping(normalized.get("runtime", {}), "runtime")
    directory = str(runtime_raw.get("directory", "")).strip()
    # Runtime paths are Linux/Pi paths even when config tests run on Windows.
    if not directory or not PurePosixPath(directory).is_absolute():
        raise GatewayConfigError("runtime.directory must be an absolute POSIX path")
    runtime = RuntimeConfig(directory)

    drivers: dict[str, DriverConfig] = {}
    for raw_name, item_any in _mapping(normalized.get("drivers"), "drivers").items():
        name = _identifier(raw_name, "drivers name")
        item = _mapping(item_any, f"drivers.{name}")
        kind = str(item.get("type", "")).strip()
        if kind != "serial":
            raise GatewayConfigError(f"drivers.{name}.type must be serial in this MVP")
        connection = _mapping(item.get("connection"), f"drivers.{name}.connection")
        io = _mapping(item.get("io", {}), f"drivers.{name}.io")
        port = str(connection.get("port", "")).strip()
        if not port:
            raise GatewayConfigError(f"drivers.{name}.connection.port must not be empty")
        data_bits = _integer(connection.get("data_bits", 8), f"drivers.{name}.connection.data_bits", minimum=5, maximum=8)
        parity = str(connection.get("parity", "none")).lower()
        if parity not in {"none", "even", "odd"}:
            raise GatewayConfigError(f"drivers.{name}.connection.parity is invalid")
        stop_bits = _integer(connection.get("stop_bits", 1), f"drivers.{name}.connection.stop_bits", minimum=1, maximum=2)
        flow = str(connection.get("flow_control", "none")).lower()
        if flow not in {"none", "rtscts", "xonxoff"}:
            raise GatewayConfigError(f"drivers.{name}.connection.flow_control is invalid")
        drivers[name] = DriverConfig(name, kind, _boolean(item.get("enabled", True), f"drivers.{name}.enabled"),
            str(item.get("label", name)), SerialConnectionConfig(port,
            _integer(connection.get("baudrate", 230400), f"drivers.{name}.connection.baudrate", minimum=1), data_bits, parity, stop_bits, flow),
            SerialIoConfig(_integer(io.get("read_size", 4096), f"drivers.{name}.io.read_size", minimum=1),
            _positive_float(io.get("read_timeout", 0.05), f"drivers.{name}.io.read_timeout"),
            _positive_float(io.get("write_timeout", 2.0), f"drivers.{name}.io.write_timeout")))
    enabled_drivers = [item for item in drivers.values() if item.enabled]
    if len(enabled_drivers) != 1:
        raise GatewayConfigError("exactly one serial driver must be enabled in this MVP")

    protocols: dict[str, ProtocolConfig] = {}
    for raw_name, item_any in _mapping(normalized.get("protocols"), "protocols").items():
        name = _identifier(raw_name, "protocols name")
        item = _mapping(item_any, f"protocols.{name}")
        kind = str(item.get("type", "")).strip()
        protected = _boolean(item.get("protected", False), f"protocols.{name}.protected")
        label = str(item.get("label", name))
        if kind == "builtin":
            implementation = str(item.get("implementation", "")).strip()
            if implementation not in {"ota", "vda"}:
                raise GatewayConfigError(f"protocols.{name}.implementation is not an allowed builtin")
            protocols[name] = ProtocolConfig(name, kind, protected, label, implementation)
        elif kind == "delimiter":
            marker = _hex(item.get("marker_hex"), f"protocols.{name}.marker_hex")
            suffix = _hex(item.get("suffix_hex"), f"protocols.{name}.suffix_hex")
            if marker == suffix:
                raise GatewayConfigError(f"protocols.{name}.marker_hex and suffix_hex must differ")
            protocols[name] = ProtocolConfig(name, kind, protected, label, None,
                marker, suffix,
                _integer(item.get("max_frame"), f"protocols.{name}.max_frame", minimum=1, maximum=131072))
        elif kind == "mux_v1":
            if protected:
                raise GatewayConfigError(f"protocols.{name}.mux_v1 must not be protected")
            protocols[name] = ProtocolConfig(name, kind, False, label, None, b"", b"",
                _integer(item.get("max_payload", 480), f"protocols.{name}.max_payload", minimum=1, maximum=512))
        else:
            raise GatewayConfigError(f"protocols.{name}.type must be builtin, delimiter or mux_v1")

    channels: dict[str, ChannelConfig] = {}
    seen_ports: set[str] = set()
    used_pairs: set[tuple[str, str]] = set()
    used_mux_ids: set[int] = set()
    for raw_name, item_any in _mapping(normalized.get("channels"), "channels").items():
        name = _identifier(raw_name, "channels name")
        item = _mapping(item_any, f"channels.{name}")
        driver = _identifier(item.get("driver"), f"channels.{name}.driver")
        protocol = _identifier(item.get("protocol"), f"channels.{name}.protocol")
        if driver not in drivers or protocol not in protocols:
            raise GatewayConfigError(f"channels.{name} references an unknown driver or protocol")
        virtual_port = str(item.get("virtual_port", "")).strip()
        if not virtual_port or "/" in virtual_port or "\\" in virtual_port or ".." in virtual_port:
            raise GatewayConfigError(f"channels.{name}.virtual_port must be one file name (safe basename)")
        enabled = _boolean(item.get("enabled", True), f"channels.{name}.enabled")
        blocked_by = tuple(_identifier(value, f"channels.{name}.blocked_by") for value in item.get("blocked_by", []))
        unknown_modes = sorted(set(blocked_by) - {"ota"})
        if unknown_modes:
            raise GatewayConfigError(f"channels.{name}.blocked_by has unsupported mode(s): {', '.join(unknown_modes)}")
        protocol_config = protocols[protocol]
        mux_id = None
        if protocol_config.type == "mux_v1":
            mux_id = _integer(item.get("channel_id"), f"channels.{name}.channel_id", minimum=1, maximum=254)
            if mux_id in used_mux_ids:
                raise GatewayConfigError(f"channels.{name}.channel_id is duplicated")
            used_mux_ids.add(mux_id)
        elif "channel_id" in item:
            raise GatewayConfigError(f"channels.{name}.channel_id is only valid for mux_v1")
        profiles = ("vda", "watch", "laser_ota", "service", "envelope")
        profile = item.get("turn_profile", name if name in profiles else "envelope")
        if profile not in profiles:
            raise GatewayConfigError(f"channels.{name}.turn_profile must be one of {', '.join(profiles)}")
        turn_timeout = _integer(item.get("turn_timeout_ms", 80 if profile == "watch" else 120),
                                f"channels.{name}.turn_timeout_ms", minimum=1, maximum=10000)
        channel = ChannelConfig(name, virtual_port, protocol,
            _integer(item.get("priority", 0), f"channels.{name}.priority", minimum=0, maximum=255),
            blocked_by, enabled, _boolean(item.get("protected", False), f"channels.{name}.protected"), str(item.get("label", name)), driver, mux_id, profile, turn_timeout)
        if enabled:
            if not drivers[driver].enabled:
                raise GatewayConfigError(f"channels.{name} uses a disabled driver")
            if virtual_port in seen_ports:
                raise GatewayConfigError(f"virtual port is duplicated: {virtual_port}")
            pair = (driver, protocol)
            if pair in used_pairs and protocol_config.type != "mux_v1":
                raise GatewayConfigError("only one enabled channel per protocol and driver is allowed")
            seen_ports.add(virtual_port); used_pairs.add(pair)
        channels[name] = channel
    if not channels:
        raise GatewayConfigError("at least one channel must be configured")

    def required_protected_ota() -> None:
        """OTA is the sole non-removable control channel.

        Other MUX clients (including VDA) are operational configuration: they
        may be disabled or removed from YAML without weakening OTA recovery.
        Their ``blocked_by`` policy remains a scheduler concern when present.
        """
        name, implementation, channel_id, priority, port, blocked = "ota", "ota", 1, 255, "tty-ota", ()
        protocol = protocols.get(name); channel = channels.get(name)
        if (protocol is None or channel is None or
                not channel.protected or not channel.enabled):
            raise GatewayConfigError(f"protected {name} protocol and enabled channel are required")
        is_legacy = protocol.type == "builtin" and protocol.implementation == implementation and channel.channel_id is None
        is_mux = protocol.type == "mux_v1" and channel.channel_id == channel_id
        if (not (is_legacy or is_mux)) or channel.protocol != name or channel.driver != enabled_drivers[0].name or channel.priority != priority or channel.virtual_port != port or channel.blocked_by != blocked:
            raise GatewayConfigError(f"protected {name} settings cannot be changed")
    required_protected_ota()

    generic = [protocols[channel.protocol] for channel in channels.values() if channel.enabled and protocols[channel.protocol].type == "delimiter"]
    for index, left in enumerate(generic):
        if left.marker == b"#." or left.marker.startswith(b"#.") or b"\xfd" in left.marker:
            raise GatewayConfigError(f"protocols.{left.name}.marker_hex conflicts with protected framing")
        for right in generic[index + 1:]:
            if left.marker.startswith(right.marker) or right.marker.startswith(left.marker):
                raise GatewayConfigError("enabled delimiter protocol markers must not be prefixes of each other")

    primary = enabled_drivers[0]
    uart = UartConfig(primary.connection.port, primary.connection.baudrate, primary.io.read_size, primary.io.read_timeout, primary.io.write_timeout)
    # Runtime callers historically see active channels only; disabled entries
    # remain in normalized YAML for the TUI and become visible when enabled.
    active_channels = {name: channel for name, channel in channels.items() if channel.enabled}
    return GatewayConfig(2, uart, runtime, active_channels, drivers, protocols, source_version)


def load_gateway_config(path: str | Path) -> GatewayConfig:
    raw = load_raw_yaml(path)
    legacy_keys = {"server", "rx_channels", "tx_channels", "clients"}
    stale = sorted(legacy_keys.intersection(raw))
    if stale:
        raise GatewayConfigError("legacy Unix-socket schema is no longer supported: " + ", ".join(stale))
    source_version = _integer(raw.get("version", 1), "version", minimum=1, maximum=2)
    return validate_config(normalize_config(raw), source_version=source_version)
