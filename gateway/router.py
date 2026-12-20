"""Protocol-aware routing between one physical UART and fixed PTY channels."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from tools.ota_session import read_session, session_allows, session_epoch, session_path

from .config import ChannelConfig, GatewayConfig
from .drivers.base import BaseDriver
from .protocols import (
    FrameProtocol,
    MultiplexedDecoder,
    ProtocolAction,
    StreamDecoder,
    create_protocol,
    create_protocol_from_config,
)
from .protocols.mux import MuxV1Protocol
from .watch_turn import ChannelTurns, MuxTurns
from .scheduler import TxScheduler
from .transports.mux_v1 import (
    CONTROL_CHANNEL_ID,
    HARD_MAX_PAYLOAD,
    OTA_APP_READY_EVENT,
    encode_frame,
    segment_payload,
)
from .virtual_serial import VirtualSerialPort


PHYSICAL_RECONNECT_INITIAL_DELAY = 1.0
PHYSICAL_RECONNECT_MAX_DELAY = 30.0
OTA_MODE_LEASE_SECONDS = 60.0
SERVICE_WHEEL_PRIORITY = 100


@dataclass
class _ChannelRuntime:
    config: ChannelConfig
    protocol: FrameProtocol
    decoder: StreamDecoder
    port: VirtualSerialPort
    ingest_lock: asyncio.Lock
    ota_epoch: Optional[str] = None


class GatewayRouter:
    """Own routing, mode policy and whole-frame scheduling."""

    def __init__(self, config: GatewayConfig, driver: BaseDriver) -> None:
        self.config = config
        self.driver = driver
        self.ota_session_path = session_path()
        self.turns = MuxTurns()
        self.channel_turns = {}
        self.link_generation = 0
        self.scheduler = TxScheduler(driver)
        self._logger = logging.getLogger("gateway.router")
        self._active_modes: set[str] = set()
        self._policy_lock = asyncio.Lock()
        self._physical_task: Optional[asyncio.Task] = None
        self._channels: dict[str, _ChannelRuntime] = {}
        self._mux_channels: dict[int, _ChannelRuntime] = {}
        self._mux_sequences: dict[int, int] = {}
        self._mux_rx_expected: dict[int, int] = {}
        self._mode_lease_tasks: dict[str, asyncio.Task] = {}
        self._mux_stats: dict[str, int] = {"rx_frames": 0, "tx_frames": 0, "unknown_channel": 0, "blocked": 0, "delivery_failures": 0, "control_events": 0, "invalid_control": 0, "sequence_gaps": 0, "mode_lease_expirations": 0}

        channel_protocols: list[tuple[str, FrameProtocol]] = []
        runtime_directory = Path(config.runtime.directory)

        for channel_config in config.enabled_channels or tuple(config.channels.values()):
            # Manually constructed legacy GatewayConfig objects do not carry
            # protocol definitions; keep that public test/tool API working.
            protocol = (
                create_protocol_from_config(config.protocol_for(channel_config))
                if config.protocols else create_protocol(channel_config.protocol)
            )
            port = VirtualSerialPort(
                channel_config.name,
                runtime_directory / channel_config.virtual_port,
                self._make_virtual_handler(channel_config.name),
            )
            self._channels[channel_config.name] = _ChannelRuntime(
                config=channel_config,
                protocol=protocol,
                decoder=StreamDecoder(protocol),
                port=port,
                ingest_lock=asyncio.Lock(),
                ota_epoch=session_epoch(self.ota_session_path),
            )
            if channel_config.channel_id is not None:
                self._mux_channels[channel_config.channel_id] = self._channels[channel_config.name]
                self._mux_sequences[channel_config.channel_id] = 0
                if channel_config.name != "ota":
                    self.channel_turns[channel_config.name] = ChannelTurns(channel_config)
            else:
                channel_protocols.append((channel_config.name, protocol))

        # MUX is one physical-link envelope parser, even when several PTYs
        # are mapped to different IDs.  Therefore it is registered once.
        self._ota_errors = {"sequence_gaps": 0, "pty_failures": 0, "tx_failures": 0}
        if self._mux_channels:
            self._mux_protocol = MuxV1Protocol(HARD_MAX_PAYLOAD)
            channel_protocols.append(("__mux_v1__", self._mux_protocol))

        self._physical_decoder = MultiplexedDecoder(channel_protocols)

    @property
    def active_modes(self) -> frozenset[str]:
        return frozenset(self._active_modes)

    @property
    def arbitration_status(self):
        record = read_session(self.ota_session_path)
        return {
            "active_modes": sorted(self.active_modes),
            "ota_session_protocol": 1,
            "ota_session": (
                {key: record.get(key) for key in ("owner", "phase", "nodes")} if record else None
            ),
        }

    @property
    def virtual_paths(self) -> dict[str, str]:
        return {
            name: str(runtime.port.path)
            for name, runtime in self._channels.items()
        }

    @property
    def client_status(self) -> dict[str, dict[str, object]]:
        """Read-only PTY connection hints for the operator status page."""
        return {
            name: {
                "virtual_path": str(runtime.port.path),
                "client_connected": runtime.port.client_connected,
                **({"link_crc_errors": self._mux_protocol.crc_errors, **self._ota_errors}
                   if name == "ota" and self._mux_channels else {}),
                **({"mux_turn": True,
                    "rs485_mux_turn": True,  # Compatibility with older Deploy clients.
                    "turn_timeout_ms": runtime.config.turn_timeout_ms,
                    "replies": self.channel_turns[name].completed,
                    "timeouts": self.channel_turns[name].timed_out,
                    **({"rs485_watch_turn": True} if name == "watch" else {})}
                   if name in self.channel_turns else {}),
            }
            for name, runtime in self._channels.items()
        }

    @property
    def mux_stats(self) -> dict[str, int]:
        """Read-only counters suitable for diagnostics/tests; never payload logs."""
        return dict(self._mux_stats)

    def _make_virtual_handler(self, channel: str):
        async def handle(data: bytes) -> None:
            await self.handle_virtual_bytes(channel, data)

        return handle

    async def start(self) -> None:
        await self.scheduler.start()
        try:
            for runtime in self._channels.values():
                await runtime.port.start()
        except Exception:
            await self.stop()
            raise
        self._physical_task = asyncio.create_task(
            self._physical_read_loop(),
            name=f"{self.driver.name}-physical-rx",
        )

    async def stop(self) -> None:
        for lease_task in tuple(self._mode_lease_tasks.values()):
            lease_task.cancel()
        self._mode_lease_tasks.clear()
        task, self._physical_task = self._physical_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        for runtime in reversed(tuple(self._channels.values())):
            await runtime.port.stop()
        await self.scheduler.stop()
        await self.driver.disconnect()

    async def _physical_read_loop(self) -> None:
        """Keep PTYs alive while the physical UART reconnects with backoff.

        A physical disconnect must not make clients fall back to the raw UART.
        Queued/in-flight requests are never replayed: callers receive the write
        failure and decide their own protocol-safe recovery.
        """
        delay = PHYSICAL_RECONNECT_INITIAL_DELAY
        while True:
            try:
                await self.driver.connect()
                self._mux_rx_expected.clear()
                self._logger.info("physical UART connected: %s", self.driver.name)
                delay = PHYSICAL_RECONNECT_INITIAL_DELAY
                async for chunk in self.driver.read_chunks():
                    await self.handle_physical_bytes(chunk)
                raise ConnectionError("physical UART read stream ended")
            except asyncio.CancelledError:
                raise
            except Exception as error:
                self._logger.warning(
                    "physical UART unavailable (%s); retrying in %.1fs",
                    error,
                    delay,
                )
                self.link_generation += 1
                self._physical_decoder.buffer.clear()
                self.turns.reset()
                for channel in self.channel_turns.values():
                    channel.reset()
                await self.driver.disconnect()
                await asyncio.sleep(delay)
                delay = min(delay * 2.0, PHYSICAL_RECONNECT_MAX_DELAY)

    def _discard_ota_input(self, runtime, epoch):
        runtime.port.discard_input()
        runtime.decoder.buffer.clear()
        channel_id = runtime.config.channel_id
        turns = self.channel_turns.get(runtime.config.name)
        if turns is not None:
            turns.reset()
        if channel_id is not None:
            # A sequence gap tells STM32 to discard a partial pre-OTA frame.
            self._mux_sequences[channel_id] = (self._mux_sequences[channel_id] + 1) & 0xFFFF
        runtime.ota_epoch = epoch
        self._mux_stats["blocked"] += 1

    def _session_allows_tx(self, name, epoch):
        return (
            epoch == session_epoch(self.ota_session_path)
            and session_allows(self.ota_session_path, name)
        )

    async def handle_virtual_bytes(
        self,
        channel_name: str,
        data: bytes,
    ) -> None:
        try:
            runtime = self._channels[channel_name]
        except KeyError as error:
            raise ValueError(f"unknown virtual channel: {channel_name}") from error

        ingress_epoch = session_epoch(self.ota_session_path)
        async with runtime.ingest_lock:
            current_epoch = session_epoch(self.ota_session_path)
            if channel_name not in ("ota", "laser_ota") and (
                current_epoch != runtime.ota_epoch or current_epoch != ingress_epoch
            ):
                self._discard_ota_input(runtime, current_epoch)
                return
            if runtime.config.channel_id is not None:
                await self._handle_mux_virtual_bytes(runtime, data, ingress_epoch)
                return
            for frame in runtime.decoder.feed(data):
                async with self._policy_lock:
                    if not self._session_allows_tx(channel_name, ingress_epoch):
                        self._mux_stats["blocked"] += 1
                        return
                    blockers = set(runtime.config.blocked_by).intersection(
                        self._active_modes
                    )
                    if blockers:
                        self._logger.warning(
                            "drop TX channel=%s blocked_by=%s bytes=%d",
                            channel_name,
                            ",".join(sorted(blockers)),
                            len(frame),
                        )
                        continue

                    self._apply_action(runtime.protocol.on_tx(frame))
                    async def transmit(data):
                        if self._session_allows_tx(channel_name, ingress_epoch):
                            await self.driver.write(data)

                    completion = await self.scheduler.enqueue(
                        frame,
                        runtime.config.priority,
                        transmit,
                    )

                try:
                    await completion
                except Exception as error:
                    # A physical reconnect must keep the PTYs and gatewayd
                    # alive.  The caller receives no false success; its own
                    # protocol timeout/recovery policy decides the retry.
                    self._logger.warning(
                        "drop TX channel=%s because physical UART is unavailable (%s)",
                        channel_name,
                        error,
                    )
                    continue
                self._logger.debug(
                    "TX channel=%s priority=%d bytes=%d",
                    channel_name,
                    runtime.config.priority,
                    len(frame),
                )

    async def _handle_mux_virtual_bytes(self, runtime: _ChannelRuntime, data: bytes, epoch) -> None:
        """Queue complete requests and check ownership again at transmit time."""
        channel_id = runtime.config.channel_id
        assert channel_id is not None
        max_payload = self.config.protocol_for(runtime.config).max_frame
        name = runtime.config.name
        channel = self.channel_turns.get(name)
        generation = self.link_generation
        if (not self._session_allows_tx(name, epoch)
                or set(runtime.config.blocked_by).intersection(self._active_modes)):
            self._mux_stats["blocked"] += 1
            return
        messages = (channel.split_requests(data, max_payload) if channel
                    else segment_payload(data, max_payload))
        for message in messages:
            async with self._policy_lock:
                if not self._session_allows_tx(name, epoch):
                    self._mux_stats["blocked"] += 1
                    return
                # The gateway never parses OTA inner payload.  Any byte sent
                # through the protected OTA PTY starts exclusive ownership.
                # Release is possible only after the physical APP_READY event.
                if runtime.config.name == "ota":
                    self._apply_action(ProtocolAction(activate_mode="ota"))
                    self._refresh_mode_lease("ota", OTA_MODE_LEASE_SECONDS)
                blockers = set(runtime.config.blocked_by).intersection(self._active_modes)
                if blockers:
                    self._mux_stats["blocked"] += 1
                    self._logger.warning("drop MUX TX channel=%s blocked_by=%s bytes=%d", runtime.config.name, ",".join(sorted(blockers)), len(message))
                    return
                async def transmit(request):
                    if generation != self.link_generation:
                        raise ConnectionError("UART reconnected before transmission")
                    # OTA may have taken ownership after this job was enqueued.
                    if (not self._session_allows_tx(name, epoch)
                            or set(runtime.config.blocked_by).intersection(self._active_modes)):
                        self._mux_stats["blocked"] += 1
                        return
                    envelopes = bytearray()
                    for payload in segment_payload(request, max_payload):
                        sequence = self._mux_sequences[channel_id]
                        envelopes.extend(encode_frame(channel_id, sequence, payload, max_payload=max_payload))
                        self._mux_sequences[channel_id] = (sequence + 1) & 0xFFFF
                    if channel:
                        await self.turns.exchange(
                            self.driver.write, channel, channel.key(request, request=True), bytes(envelopes)
                        )
                    else:
                        await self.driver.write(bytes(envelopes))
                    self._mux_stats["tx_frames"] += (len(request) + max_payload - 1) // max_payload

                priority = runtime.config.priority
                # CH8 wheel-control v2 has a 300 ms watchdog. Promote only its
                # command frames, keeping status/diagnostics at channel priority.
                if (channel and channel.profile == "service" and len(message) == 34
                        and message[3] == 18 and message[16:18] == b"\x02\x00"
                        and 1 <= message[18] <= 4):
                    priority = max(priority, SERVICE_WHEEL_PRIORITY)
                completion = await self.scheduler.enqueue(message, priority, transmit)
            try:
                await completion
            except Exception as error:
                if runtime.config.name == "ota":
                    self._ota_errors["tx_failures"] += 1
                self._logger.warning("drop MUX TX channel=%s because physical UART is unavailable (%s)", runtime.config.name, error)
                return

    async def handle_physical_bytes(self, data: bytes) -> None:
        if data:
            self.turns.on_rx_bytes()
        for decoded in self._physical_decoder.feed(data):
            if decoded.channel == "__mux_v1__":
                await self._handle_mux_physical_frame(decoded.frame)
                continue
            runtime = self._channels[decoded.channel]
            async with self._policy_lock:
                self._apply_action(runtime.protocol.on_rx(decoded.frame))

            delivered = await runtime.port.write_to_client(decoded.frame)
            if not delivered:
                self._logger.debug(
                    "RX channel=%s dropped because PTY client is closed",
                    decoded.channel,
                )

    async def _handle_mux_physical_frame(self, frame: bytes) -> None:
        """Route only a CRC-validated MUX payload to the registered ID."""
        channel_id = frame[3]
        sequence = int.from_bytes(frame[7:9], "little")
        payload_length = int.from_bytes(frame[5:7], "little")
        payload = frame[9:9 + payload_length]
        if channel_id == CONTROL_CHANNEL_ID:
            async with self._policy_lock:
                if payload == OTA_APP_READY_EVENT:
                    self._mux_stats["control_events"] += 1
                    self._apply_action(ProtocolAction(release_mode="ota"))
                else:
                    self._mux_stats["invalid_control"] += 1
                    self._logger.warning("drop unknown MUX control event sequence=%d bytes=%d", sequence, payload_length)
            return
        runtime = self._mux_channels.get(channel_id)
        expected_sequence = self._mux_rx_expected.get(channel_id)
        if expected_sequence is not None and sequence != expected_sequence:
            self._mux_stats["sequence_gaps"] += 1
            if runtime and runtime.config.name == "ota":
                self._ota_errors["sequence_gaps"] += 1
            self._logger.warning("MUX RX sequence gap channel_id=%d expected=%d received=%d", channel_id, expected_sequence, sequence)
        self._mux_rx_expected[channel_id] = (sequence + 1) & 0xFFFF
        if runtime is None:
            self._mux_stats["unknown_channel"] += 1
            self._logger.warning("drop MUX RX unknown channel_id=%d sequence=%d bytes=%d", channel_id, sequence, payload_length)
            return
        if runtime.config.name == "ota" and "ota" in self._active_modes:
            self._refresh_mode_lease("ota", OTA_MODE_LEASE_SECONDS)
        self.turns.on_payload(channel_id, payload)
        delivered = await runtime.port.write_to_client(payload)
        self._mux_stats["rx_frames"] += 1
        if not delivered:
            self._mux_stats["delivery_failures"] += 1
            if runtime.config.name == "ota":
                self._ota_errors["pty_failures"] += 1
            self._logger.debug("MUX RX channel=%s dropped because PTY client is closed", runtime.config.name)

    def _refresh_mode_lease(self, mode: str, seconds: float) -> None:
        previous = self._mode_lease_tasks.pop(mode, None)
        if previous is not None:
            previous.cancel()
        self._mode_lease_tasks[mode] = asyncio.create_task(self._expire_mode_after(mode, seconds), name=f"gateway-mode-lease-{mode}")

    async def _expire_mode_after(self, mode: str, seconds: float) -> None:
        current = asyncio.current_task()
        try:
            await asyncio.sleep(seconds)
            async with self._policy_lock:
                if mode in self._active_modes:
                    self._active_modes.remove(mode)
                    self._mux_stats["mode_lease_expirations"] += 1
                    self._logger.error("mode lease expired; releasing mode=%s after %.1fs inactivity", mode, seconds)
        except asyncio.CancelledError:
            return
        finally:
            if self._mode_lease_tasks.get(mode) is current:
                self._mode_lease_tasks.pop(mode, None)

    def _apply_action(self, action: ProtocolAction) -> None:
        if action.activate_mode:
            if action.activate_mode not in self._active_modes:
                self._active_modes.add(action.activate_mode)
                for name, channel in self.channel_turns.items():
                    if action.activate_mode in self._channels[name].config.blocked_by and channel.requests:
                        channel.requests.buffer.clear()
                self._logger.info("mode activated: %s", action.activate_mode)

        if action.release_mode:
            lease_task = self._mode_lease_tasks.pop(action.release_mode, None)
            if lease_task is not None:
                lease_task.cancel()
            if action.release_mode in self._active_modes:
                self._active_modes.remove(action.release_mode)
                self._logger.info("mode released: %s", action.release_mode)
