#!/usr/bin/env python3
"""Own the physical B300 UART and expose protocol-specific virtual serial ports."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
from pathlib import Path

from gateway.config import GatewayConfig, load_gateway_config
from gateway.drivers import UartDriver
from gateway.router import GatewayRouter


def publish_status_file(
    path: Path,
    payload: dict,
    previous: bytes | None,
    last_write: float,
    now: float,
    heartbeat: float = 2.0,
) -> tuple[bytes, float]:
    """Atomically publish changed status, plus a bounded periodic heartbeat."""
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if encoded == previous and path.exists() and now - last_write < heartbeat:
        return previous, last_write
    temporary = path.with_suffix(".json.tmp")
    temporary.write_bytes(encoded)
    os.replace(temporary, path)
    return encoded, now


def build_uart(config: GatewayConfig) -> UartDriver:
    driver = config.primary_driver
    uart = driver.connection
    io = driver.io
    return UartDriver(
        uart.port,
        uart.baudrate,
        name=driver.name,
        read_size=io.read_size,
        timeout=io.read_timeout,
        write_timeout=io.write_timeout,
    )


async def run(args: argparse.Namespace) -> None:
    config = load_gateway_config(args.config)
    router = GatewayRouter(config, build_uart(config))
    status_path = Path(config.runtime.directory) / "gateway-status.json"
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for signame in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signame, stop_event.set)

    await router.start()

    async def publish_status() -> None:
        previous: bytes | None = None
        last_write = 0.0
        while True:
            payload = {"version": 1, "channels": router.client_status, "arbitration": router.arbitration_status}
            previous, last_write = publish_status_file(
                status_path,
                payload,
                previous,
                last_write,
                loop.time(),
            )
            await asyncio.sleep(0.5)

    status_task = asyncio.create_task(publish_status(), name="gateway-operator-status")
    try:
        logging.info(
            "gatewayd ready: physical=%s baud=%d virtual=%s",
            config.primary_driver.connection.port,
            config.primary_driver.connection.baudrate,
            ", ".join(
                f"{name}={path}"
                for name, path in router.virtual_paths.items()
            ),
        )
        await stop_event.wait()
    finally:
        status_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await status_task
        with contextlib.suppress(OSError):
            status_path.unlink()
        await router.stop()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="B300 protocol-aware virtual serial gateway"
    )
    parser.add_argument("--config", default="gateway.yaml")
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=("DEBUG", "INFO", "WARNING", "ERROR"),
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    asyncio.run(run(args))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
