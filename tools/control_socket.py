"""Bounded JSON messages for the local WebUI-to-otad control socket."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any


MAX_CONTROL_MESSAGE_BYTES = 1024 * 1024


def recv_json_message(
    connection: socket.socket,
    max_bytes: int = MAX_CONTROL_MESSAGE_BYTES,
) -> dict[str, Any]:
    """Read one JSON object from a half-closed stream, bounded by ``max_bytes``."""
    if max_bytes < 1:
        raise ValueError("control message size limit must be positive")
    payload = bytearray()
    while True:
        remaining = max_bytes + 1 - len(payload)
        chunk = connection.recv(min(65536, remaining))
        if not chunk:
            break
        payload.extend(chunk)
        if len(payload) > max_bytes:
            raise ValueError("control message exceeds the size limit")
    if not payload:
        raise ValueError("control socket returned an empty message")
    message = json.loads(payload.decode("utf-8"))
    if not isinstance(message, dict):
        raise ValueError("control message must be a JSON object")
    return message


def request_json(
    socket_path: str | Path,
    request: dict[str, Any],
    *,
    timeout: float = 2.0,
    max_bytes: int = MAX_CONTROL_MESSAGE_BYTES,
) -> dict[str, Any]:
    """Send one request and read one complete response from a Unix stream socket."""
    encoded = json.dumps(request).encode("utf-8")
    if len(encoded) > max_bytes:
        raise ValueError("control request exceeds the size limit")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(str(socket_path))
        connection.sendall(encoded)
        connection.shutdown(socket.SHUT_WR)
        return recv_json_message(connection, max_bytes=max_bytes)
