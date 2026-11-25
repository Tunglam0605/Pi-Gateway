"""Explicit protocol registry."""

from __future__ import annotations

from typing import TYPE_CHECKING, Type

from .base import FrameProtocol
from .ota import OtaProtocol
from .vda import VdaProtocol
from .generic import DelimiterProtocol
from .mux import MuxV1Protocol
# CHANNEL-GENERATOR: imports


_PROTOCOLS: dict[str, Type[FrameProtocol]] = {
    OtaProtocol.name: OtaProtocol,
    VdaProtocol.name: VdaProtocol,
    # CHANNEL-GENERATOR: entries
}


def create_protocol(name: str) -> FrameProtocol:
    try:
        protocol_type = _PROTOCOLS[name]
    except KeyError as error:
        supported = ", ".join(sorted(_PROTOCOLS))
        raise ValueError(
            f"unknown protocol {name!r}; supported: {supported}"
        ) from error
    return protocol_type()


def create_protocol_from_config(config: "ProtocolConfig") -> FrameProtocol:
    """Create only one of the explicitly supported, data-defined protocols."""
    if config.type == "builtin" and config.implementation:
        return create_protocol(config.implementation)
    if config.type == "delimiter":
        return DelimiterProtocol(config.name, config.marker, config.suffix, config.max_frame)
    if config.type == "mux_v1":
        return MuxV1Protocol(config.max_frame)
    raise ValueError("unsupported protocol configuration")


def available_protocols() -> tuple[str, ...]:
    return tuple(sorted(_PROTOCOLS))


if TYPE_CHECKING:  # avoid a runtime configuration import cycle
    from ..config import ProtocolConfig
