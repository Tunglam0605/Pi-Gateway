"""B300 protocol-aware virtual serial gateway."""

from .config import (
    ChannelConfig,
    GatewayConfig,
    GatewayConfigError,
    RuntimeConfig,
    DriverConfig,
    ProtocolConfig,
    SerialConnectionConfig,
    SerialIoConfig,
    UartConfig,
    load_raw_yaml,
    migrate_v1_to_v2,
    normalize_config,
    validate_config,
    load_gateway_config,
)
from .router import GatewayRouter
from .scheduler import TxScheduler
from .virtual_serial import VirtualSerialPort

__all__ = [
    "ChannelConfig",
    "GatewayConfig",
    "GatewayConfigError",
    "GatewayRouter",
    "DriverConfig",
    "ProtocolConfig",
    "RuntimeConfig",
    "SerialConnectionConfig",
    "SerialIoConfig",
    "TxScheduler",
    "UartConfig",
    "VirtualSerialPort",
    "load_gateway_config",
    "load_raw_yaml",
    "migrate_v1_to_v2",
    "normalize_config",
    "validate_config",
]
