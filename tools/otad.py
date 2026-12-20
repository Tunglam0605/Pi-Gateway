#!/usr/bin/env python3
"""Background OTA owner for B300.

otad is the only OTA process allowed to open /run/b300/tty-ota.  It performs
automatic recovery only after STM32 emits OTACHECK.  Local TUIs use the control
socket to inspect state or request a confirmed manual upload.
"""

from __future__ import annotations

import json
import logging
import os
import pathlib
import secrets
import shutil
import socket
import threading
import time
import sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from datetime import datetime

from core import (
    APP_HOME,
    BACKUP_DIR,
    DEFAULT_BAUDRATE,
    DEFAULT_VIRTUAL_PORT,
    FIRMWARE_DIR,
    OTAD_SOCKET,
    hex_value,
    image_details,
    parse_info,
)
from uart import (
    DEFAULT_CHUNK_SIZE,
    B300OtaClient,
    OtaProtocolError,
    OtaRejected,
    parse_update_check_frame,
    validate_application_target,
)
try:
    from .ota_session import OtaSession, read_session
    from .control_socket import MAX_CONTROL_MESSAGE_BYTES, recv_json_message
    from .firmware_library_lock import firmware_library_lock
except ImportError:  # Running tools/otad.py directly adds tools/ to sys.path.
    from ota_session import OtaSession, read_session
    from control_socket import MAX_CONTROL_MESSAGE_BYTES, recv_json_message
    from firmware_library_lock import firmware_library_lock


class OtaDaemon:
    FIRMWARE_LIBRARY_LEASE_SECONDS = 10.0
    AUTO_OTA_STATE_NAME = ".auto-ota.json"
    AUDIT_DIRECTORY_NAME = "notifications"
    AUDIT_SEGMENT_MAX_BYTES = 8 * 1024 * 1024
    AUDIT_TOTAL_MAX_BYTES = 512 * 1024 * 1024
    AUDIT_READ_LIMIT = 200

    def __init__(self, socket_path: pathlib.Path = OTAD_SOCKET) -> None:
        from tools.laser_ota.jobs import LaserJobs
        self.laser_jobs = LaserJobs(APP_HOME)
        self.ota_session_path = APP_HOME / ".ota-session.json"
        self._main_session = None
        self.socket_path = socket_path
        self.lock = threading.RLock()
        self.serial_port = None
        self.client: B300OtaClient | None = None
        self.device: dict | None = None
        self.firmware: dict | None = None
        self.phase = "DISCONNECTED"
        self.progress: float | None = None
        self.progress_text = "Waiting for gateway PTY"
        self.sent_chunks = 0
        self.total_chunks = 0
        self.sent_bytes = 0
        self.started_at: float | None = None
        self.finished_at: float | None = None
        self.last_result: dict | None = None
        self.last_otacheck_at: str | None = None
        self.logs: list[dict] = []
        self.auto_ota_enabled = self._load_auto_ota_enabled()
        self._auto_ota_disabled_notice_at = 0.0
        self.ota_source: str | None = None
        self.worker: threading.Thread | None = None
        self.manual_update_deadline: float | None = None
        self.stop_event = threading.Event()
        self.next_connect_at = 0.0
        self._firmware_cache_lock = threading.Lock()
        self._firmware_cache: dict[str, tuple[tuple[int, int], dict | None]] = {}
        self._firmware_library_lease_token: str | None = None
        self._firmware_library_lease_deadline: float | None = None
        self.firmware_library_lock_path = APP_HOME / ".firmware-library.lock"
        self._folder_firmware_snapshot: dict | None = None

    def _foreign_ota_session(self):
        record = read_session(self.ota_session_path)
        return bool(record and record.get('owner') != 'main')

    def _claim_main_session(self):
        if self._main_session is None:
            session = OtaSession(self.ota_session_path)
            session.claim('main', recover=True)
            self._main_session = session
        self._main_session.assert_owned('main')
        self._main_session.activate()

    def _laser_ota_guard(self):
        if self._foreign_ota_session() or (APP_HOME / 'laser-canopen-ota/.laser-ota-incomplete.json').exists():
            raise OtaProtocolError('Laser OTA owns the session or requires recovery')

    @property
    def auto_ota_state_path(self) -> pathlib.Path:
        return APP_HOME / self.AUTO_OTA_STATE_NAME

    @property
    def audit_directory(self) -> pathlib.Path:
        return APP_HOME / self.AUDIT_DIRECTORY_NAME

    def _audit_segments(self) -> list[pathlib.Path]:
        if not self.audit_directory.is_dir():
            return []
        return sorted(
            (path for path in self.audit_directory.glob("events-*.jsonl")
             if path.is_file() and not path.is_symlink()),
            key=lambda path: path.name,
        )

    def _audit_segment_for_append(self, record_size: int) -> pathlib.Path:
        directory = self.audit_directory
        directory.mkdir(parents=True, exist_ok=True)
        day = datetime.now().strftime("%Y%m%d")
        segments = self._audit_segments()
        current = next((path for path in reversed(segments)
                        if path.name.startswith(f"events-{day}-")), None)
        if current is not None and current.stat().st_size + record_size <= self.AUDIT_SEGMENT_MAX_BYTES:
            return current
        suffixes = [
            int(path.stem.rsplit("-", 1)[-1]) for path in segments
            if path.name.startswith(f"events-{day}-") and path.stem.rsplit("-", 1)[-1].isdigit()
        ]
        return directory / f"events-{day}-{(max(suffixes) + 1 if suffixes else 0):04d}.jsonl"

    def _prune_audit_before_append(self, target: pathlib.Path, record_size: int) -> None:
        segments = self._audit_segments()
        total = sum(path.stat().st_size for path in segments)
        for segment in segments:
            if total + record_size <= self.AUDIT_TOTAL_MAX_BYTES:
                break
            if segment == target:
                continue
            size = segment.stat().st_size
            segment.unlink()
            total -= size
        if total + record_size > self.AUDIT_TOTAL_MAX_BYTES:
            raise OSError("OTA notification store has no removable segment capacity")

    def audit(self, source: str, event: str, message: str, level: str = "INFO") -> None:
        if source not in {"AUTO", "MANUAL", "SYSTEM"}:
            raise ValueError("invalid audit source")
        record = {
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "level": level,
            "source": source,
            "event": event,
            "message": message[:4096],
        }
        encoded = (json.dumps(record, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
        try:
            with self.lock:
                target = self._audit_segment_for_append(len(encoded))
                self._prune_audit_before_append(target, len(encoded))
                with target.open("ab") as stream:
                    stream.write(encoded)
                    stream.flush()
                    os.fsync(stream.fileno())
        except OSError as error:
            logging.getLogger("otad").warning("Could not persist OTA notification: %s", error)

    def _recent_audit(self, limit: object) -> dict:
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= self.AUDIT_READ_LIMIT:
            return {"ok": False, "error": f"notification limit must be 1..{self.AUDIT_READ_LIMIT}"}
        records: list[dict] = []
        try:
            for segment in self._audit_segments():
                with segment.open("r", encoding="utf-8") as stream:
                    for line in stream:
                        try:
                            record = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if (isinstance(record, dict) and
                                all(isinstance(record.get(field), str)
                                    for field in ("time", "level", "source", "event", "message"))):
                            records.append(record)
        except OSError as error:
            return {"ok": False, "error": f"cannot read OTA notifications: {error}"}
        return {"ok": True, "notifications": records[-limit:]}

    def _load_auto_ota_enabled(self) -> bool:
        try:
            stored = json.loads(self.auto_ota_state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return True
        except (OSError, ValueError, TypeError) as error:
            self.log(f"Invalid auto OTA state; automatic OTA remains disabled: {error}", "WARN")
            return False
        enabled = stored.get("auto_ota_enabled") if isinstance(stored, dict) else None
        if isinstance(enabled, bool):
            return enabled
        self.log("Invalid auto OTA state; automatic OTA remains disabled", "WARN")
        return False

    def _store_auto_ota_enabled(self, enabled: bool) -> None:
        state_path = self.auto_ota_state_path
        state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = state_path.with_name(f".{state_path.name}-{secrets.token_hex(8)}")
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump({"auto_ota_enabled": enabled}, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, state_path)
        except OSError:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            raise

    def _set_auto_ota_enabled(self, enabled: object) -> dict:
        if not isinstance(enabled, bool):
            return {"ok": False, "error": "auto OTA enabled must be a boolean"}
        with self.lock:
            if read_session(self.ota_session_path) or self.phase != "IDLE" or self._upload_active():
                return {"ok": False, "error": "auto OTA can only change while otad is IDLE"}
            try:
                self._store_auto_ota_enabled(enabled)
            except OSError as error:
                return {"ok": False, "error": f"cannot persist auto OTA state: {error}"}
            self.auto_ota_enabled = enabled
            self.progress = None
            self.progress_text = (
                "Automatic OTA enabled; waiting for OTACHECK or manual command"
                if enabled else "Automatic OTA disabled; OTACHECK will be ignored"
            )
            self.finished_at = time.monotonic()
            self.log(self.progress_text, "INFO")
            self.audit("SYSTEM", "auto_ota_changed", self.progress_text)
            return {
                "ok": True,
                "auto_ota_enabled": enabled,
                "message": self.progress_text,
                "status": self.status(),
            }

    def log(self, message: str, level: str = "INFO") -> None:
        with self.lock:
            self.logs.append({
                "time": datetime.now().strftime("%H:%M:%S"),
                "level": level,
                "text": message,
            })
            self.logs = self.logs[-200:]
        severity = {
            "ERR": logging.ERROR,
            "WARN": logging.WARNING,
            "OK": logging.INFO,
            "TX": logging.INFO,
        }.get(level, logging.INFO)
        logging.getLogger("otad").log(severity, message)

    @staticmethod
    def _summary(firmware: dict | None) -> dict | None:
        if firmware is None:
            return None
        return {
            key: str(value) if isinstance(value, pathlib.Path) else value
            for key, value in firmware.items()
            if key not in {"image", "manifest"}
        }

    def status(self) -> dict:
        with self.lock:
            end_time = self.finished_at if self.finished_at is not None else time.monotonic()
            elapsed = 0.0 if self.started_at is None else max(0.0, end_time - self.started_at)
            device = dict(self.device) if self.device else None
            status = {
                "ok": True,
                "owner": "otad",
                "connected": self.client is not None,
                "port": DEFAULT_VIRTUAL_PORT,
                "baud": DEFAULT_BAUDRATE,
                "phase": self.phase,
                "progress": self.progress,
                "progress_text": self.progress_text,
                "sent_chunks": self.sent_chunks,
                "total_chunks": self.total_chunks,
                "sent_bytes": self.sent_bytes,
                "elapsed_s": elapsed,
                "operation_started_at": self.started_at,
                "device": device,
                "firmware": self._summary(self.firmware),
                "last_result": dict(self.last_result) if self.last_result else None,
                "last_otacheck_at": self.last_otacheck_at,
                "auto_ota_enabled": self.auto_ota_enabled,
                "ota_source": self.ota_source,
                "logs": list(self.logs[-40:]),
            }
        lease_active = self._firmware_library_lease_active()
        with firmware_library_lock(
                self.firmware_library_lock_path, exclusive=False,
                blocking=False) as acquired:
            if acquired and not lease_active:
                try:
                    self._folder_firmware_snapshot = self._latest_folder_firmware(
                        device.get("board") if device else None
                    )
                except OSError:
                    # A manually managed file may disappear between directory
                    # enumeration and stat.  Keep the last coherent snapshot.
                    pass
            session = read_session(self.ota_session_path)
            status['ota_session_protocol'] = 1
            status['ota_session'] = ({key: session.get(key) for key in ('owner','phase','nodes')}
                                     if session else None)
            status['ota_recovery_required'] = bool(session and session.get('phase') == 'recovery_required')
            status["firmware_library_busy"] = lease_active or not acquired
            status["folder_firmware"] = self._summary(self._folder_firmware_snapshot)
        return status

    def _disconnect(self) -> None:
        if self.serial_port is not None:
            try:
                self.serial_port.close()
            except OSError:
                pass
        self.serial_port = None
        self.client = None
        self.device = None

    def _ensure_connected(self) -> bool:
        if self.client is not None:
            return True
        if time.monotonic() < self.next_connect_at:
            return False
        try:
            import serial
            options = dict(port=DEFAULT_VIRTUAL_PORT, baudrate=DEFAULT_BAUDRATE,
                           timeout=0.05, write_timeout=2.0)
            try:
                self.serial_port = serial.Serial(exclusive=True, **options)
            except TypeError:
                self.serial_port = serial.Serial(**options)
            self.client = B300OtaClient(self.serial_port, verbose=False)
            self.device = parse_info(self.client.info())
            if str(self.device.get("mode", "")).upper() == "BOOT":
                self.phase = "WAIT_OTACHECK"
                self.progress_text = "Bootloader connected; waiting for STM32 OTACHECK"
            else:
                self.phase = "IDLE"
                self.progress_text = "Connected; waiting for OTACHECK or manual command"
            self.log(f"Connected {DEFAULT_VIRTUAL_PORT}; board {self.device.get('board', '?')}")
            return True
        except (ImportError, OSError, OtaProtocolError) as error:
            self._disconnect()
            self.phase = "DISCONNECTED"
            self.progress_text = f"Waiting for gateway PTY: {error}"
            self.next_connect_at = time.monotonic() + 1.0
            return False

    @staticmethod
    def _is_firmware(path: pathlib.Path) -> bool:
        return path.is_file() and path.suffix.lower() in {".hex", ".ihx", ".bin"}

    def _candidates(self) -> list[dict]:
        candidates: list[dict] = []
        seen: set[str] = set()
        with self._firmware_cache_lock:
            for path in FIRMWARE_DIR.rglob("*"):
                if not self._is_firmware(path):
                    continue
                try:
                    stat = path.stat()
                    key = str(path.resolve())
                    signature = (stat.st_size, stat.st_mtime_ns)
                except OSError:
                    continue
                seen.add(key)
                cached = self._firmware_cache.get(key)
                if cached is not None and cached[0] == signature:
                    package = cached[1]
                else:
                    try:
                        package = image_details(path)
                    except (OSError, OtaProtocolError):
                        package = None
                    self._firmware_cache[key] = (signature, package)
                if package is not None:
                    candidates.append(package)
            for stale in self._firmware_cache.keys() - seen:
                del self._firmware_cache[stale]
        return candidates

    def _latest_folder_firmware(self, board: str | None = None) -> dict | None:
        """Return the newest valid package visible to the operator.

        This is independent from ``self.firmware``, which represents a package
        selected for a current or previous OTA transaction.  The status page
        must instead reflect what is actually in the Pi firmware folder now.
        """
        candidates = self._candidates()
        if board:
            candidates = [candidate for candidate in candidates if candidate["board"] == board]
        if not candidates:
            return None
        existing: list[tuple[float, dict]] = []
        for candidate in candidates:
            try:
                existing.append((candidate["path"].stat().st_mtime, candidate))
            except OSError:
                continue
        return max(existing, key=lambda item: item[0])[1] if existing else None

    def _select_firmware(self, board: str) -> dict | None:
        """Select the newest valid package for a board, regardless of version."""
        candidates = [candidate for candidate in self._candidates() if candidate["board"] == board]
        if not candidates:
            return None
        existing: list[tuple[float, dict]] = []
        for candidate in candidates:
            try:
                existing.append((candidate["path"].stat().st_mtime, candidate))
            except OSError:
                continue
        return max(existing, key=lambda item: item[0])[1] if existing else None

    def _backup(self, firmware: dict) -> None:
        board = "".join(ch if ch.isalnum() or ch in "_.-" else "_" for ch in firmware["board"])
        target = BACKUP_DIR / board / firmware["version"]
        target.mkdir(parents=True, exist_ok=True)
        destination = target / firmware["path"].name
        shutil.copy2(firmware["path"], destination)

    def _start_upload(self, firmware: dict, source: str) -> tuple[bool, str]:
        if self._firmware_library_lease_active():
            return False, "firmware library is being changed; OTA start is temporarily blocked"
        if self.worker is not None and self.worker.is_alive():
            return False, "OTA is already active"
        if self.client is None or self.device is None:
            return False, "OTA transport is disconnected"
        try:
            validate_application_target(firmware["manifest"], self.device)
        except OtaProtocolError as error:
            return False, str(error)
        try:
            self._laser_ota_guard()
            self._claim_main_session()
        except (OSError, RuntimeError, OtaProtocolError) as error:
            return False, str(error)
        self.firmware = firmware
        self.ota_source = source
        self.manual_update_deadline = None
        self.worker = threading.Thread(target=self._upload_worker, args=(source,), daemon=True)
        self.worker.start()
        return True, "OTA started"

    def _upload_active(self) -> bool:
        return self.worker is not None and self.worker.is_alive()

    def _firmware_library_lease_active(self) -> bool:
        with self.lock:
            if self._firmware_library_lease_token is None:
                return False
            deadline = self._firmware_library_lease_deadline
            if deadline is not None and time.monotonic() < deadline:
                return True
            self._firmware_library_lease_token = None
            self._firmware_library_lease_deadline = None
            return False

    def _acquire_firmware_library_lease(self) -> dict:
        with self.lock:
            if self._firmware_library_lease_active():
                return {"ok": False, "error": "firmware library is already being changed"}
            if (read_session(self.ota_session_path) or self.laser_jobs.status()['running'] or
                    self.phase != "IDLE" or self.client is None or self._upload_active() or
                    self.manual_update_deadline is not None):
                return {"ok": False, "error": "otad must be connected and IDLE"}
            token = secrets.token_urlsafe(24)
            self._firmware_library_lease_token = token
            self._firmware_library_lease_deadline = (
                time.monotonic() + self.FIRMWARE_LIBRARY_LEASE_SECONDS
            )
            return {
                "ok": True,
                "token": token,
                "expires_in": self.FIRMWARE_LIBRARY_LEASE_SECONDS,
            }

    def _release_firmware_library_lease(self, token: object) -> dict:
        with self.lock:
            if not self._firmware_library_lease_active():
                return {"ok": False, "error": "firmware library lease is not active"}
            if not isinstance(token, str) or not secrets.compare_digest(
                    token, self._firmware_library_lease_token or ""):
                return {"ok": False, "error": "firmware library lease token is invalid"}
            self._firmware_library_lease_token = None
            self._firmware_library_lease_deadline = None
            return {"ok": True}

    @staticmethod
    def _is_expected_application(device: dict, firmware: dict) -> bool:
        return (
            device.get("mode") == "APP"
            and device.get("board") == firmware["board"]
            and device.get("firmware") == hex_value(firmware["version"])
            and device.get("protocol") == hex_value(firmware["protocol"])
            and device.get("app_base") == firmware["manifest"]["base_value"]
        )

    def _confirm_application(self, client: B300OtaClient, firmware: dict,
                             timeout: float = 8.0) -> dict | None:
        """Wait for the expected application INFO after the terminal START phase."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                device = parse_info(client.info())
            except (OSError, OtaProtocolError):
                time.sleep(0.2)
                continue
            if self._is_expected_application(device, firmware):
                return device
            time.sleep(0.2)
        return None

    def _complete_upload(self, client: B300OtaClient, firmware: dict,
                         device: dict, total: int) -> None:
        self._backup(firmware)
        client.reset_receive_state()
        with self.lock:
            self.device = device
            self.phase = "COMPLETE"
            self.progress = 100.0
            self.sent_chunks = total
            self.sent_bytes = firmware["size"]
            self.progress_text = "OTA complete; application confirmed"
            self.finished_at = time.monotonic()
            self.last_result = {
                "phase": "COMPLETE",
                "text": self.progress_text,
                "finished_at": self.finished_at,
                "source": self.ota_source or "SYSTEM",
            }
        if self._main_session is not None:
            self._main_session.complete()
            self._main_session.close()
            self._main_session = None
        self.log("OTA completed; board entered APP", "OK")
        self.audit(self.ota_source or "SYSTEM", "ota_completed", self.progress_text, "OK")

    def _upload_worker(self, source: str) -> None:
        assert self.client is not None and self.firmware is not None
        client = self.client
        firmware = self.firmware
        total = (len(firmware["image"]) + DEFAULT_CHUNK_SIZE - 1) // DEFAULT_CHUNK_SIZE
        with self.lock:
            self.phase = "PRECHECK"
            self.progress = 0.0
            self.progress_text = f"{source}: preparing {total} chunks"
            self.sent_chunks = 0
            self.total_chunks = total
            self.sent_bytes = 0
            self.started_at = time.monotonic()
            self.finished_at = None
            self.last_result = None
        self.log(f"{source}: starting OTA {firmware['size']:,} bytes, {total} chunks", "TX")
        try:
            def progress(message: str) -> None:
                if message.startswith("HA22 retry"):
                    self.log(message, "WARN")
                lower = message.lower()
                with self.lock:
                    if "bootloader ready" in lower:
                        self.phase = "BOOTLOADER"
                    elif "chunk " in lower:
                        import re
                        match = re.search(r"chunk (\d+)/(\d+)", message, re.IGNORECASE)
                        if match:
                            self.phase = "TRANSFER"
                            self.sent_chunks = int(match.group(1))
                            self.total_chunks = int(match.group(2))
                            self.sent_bytes = min(self.sent_chunks * DEFAULT_CHUNK_SIZE, firmware["size"])
                            self.progress = self.sent_bytes * 100.0 / firmware["size"]
                    self.progress_text = message

            client.upload(firmware["image"], DEFAULT_CHUNK_SIZE, 8.0, firmware["manifest"], progress=progress)
            with self.lock:
                self.phase = "APP_CHECK"
                self.progress = 99.8
                self.progress_text = "Reading INFO after START"
            time.sleep(1.0)
            device = self._confirm_application(client, firmware)
            if device is None:
                raise OtaProtocolError("expected application INFO was not received after START")
            self._complete_upload(client, firmware, device, total)
        except (OSError, OtaProtocolError) as error:
            # START.OK can be lost while STM32 changes from bootloader to APP.
            # A success fallback is safe only after every HA22 chunk was ACKed,
            # and only if a fresh INFO exactly matches the uploaded package.
            if self.sent_chunks == total and not isinstance(error, OtaRejected):
                device = self._confirm_application(client, firmware)
                if device is not None:
                    self.log(f"Final ACK missed ({error}); APP verification succeeded", "WARN")
                    self._complete_upload(client, firmware, device, total)
                    return
            self._wait_for_new_otacheck(source, str(error))

    def _wait_for_new_otacheck(self, source: str, error: str) -> None:
        """End a failed transaction; only a new STM32 request may restart OTA."""
        if self.client is not None:
            self.client.reset_receive_state()
        message = f"OTA failed: {error}; waiting for new STM32 OTACHECK"
        with self.lock:
            self.phase = "WAIT_OTACHECK"
            self.progress = None
            self.progress_text = message
            self.finished_at = time.monotonic()
            self.manual_update_deadline = None
            self.last_result = {
                "phase": "FAILED",
                "text": message,
                "finished_at": self.finished_at,
                "source": source,
            }
        if self._main_session is not None:
            self._main_session.fail(error)
        self.log(message, "ERR")
        self.audit(source, "ota_failed", message, "ERR")

    def _handle_update_check(self, frame: bytes) -> None:
        if self.client is None:
            return
        with self.lock:
            self.last_otacheck_at = datetime.now().astimezone().isoformat(timespec="seconds")
        source = "MANUAL" if self.ota_source == "MANUAL" and self.manual_update_deadline is not None else "AUTO"
        if source == "AUTO" and not self.auto_ota_enabled:
            with self.lock:
                self.phase = "IDLE"
                self.progress = None
                self.progress_text = "Automatic OTA disabled; OTACHECK ignored"
                self.finished_at = time.monotonic()
            if time.monotonic() - self._auto_ota_disabled_notice_at >= 30.0:
                self.log("OTACHECK ignored because automatic OTA is disabled", "INFO")
                self.audit("AUTO", "otacheck_ignored", "OTACHECK ignored because automatic OTA is disabled")
                self._auto_ota_disabled_notice_at = time.monotonic()
            return
        try:
            self._laser_ota_guard()
            request = parse_update_check_frame(frame)
            self._claim_main_session()
            device = parse_info(self.client.info())
            if request["board"] != device["board"]:
                raise OtaProtocolError("OTACHECK board mismatch")
            mode = str(device.get("mode", "")).upper()
            if mode not in {"APP", "BOOT"}:
                raise OtaProtocolError("OTACHECK target mode is invalid")
            # OTACHECK's version is informational.  OTA selection is solely
            # by board and package modification time, so a same-version image
            # can intentionally be reflashed.
            firmware = self._select_firmware(request["board"])
            if firmware is None:
                raise OtaProtocolError("no compatible recovery firmware")
            self.device = device
            started, message = self._start_upload(firmware, source)
            if started:
                self.ota_source = source
                self.audit(source, "ota_started", f"{source}: OTA started")
            self.log(f"OTACHECK: {message}" if started else f"OTACHECK blocked: {message}", "INFO")
        except (OSError, OtaProtocolError, RuntimeError) as error:
            if self._main_session is not None:
                self._main_session.fail(error)
            self.log(f"OTACHECK blocked: {error}", "WARN")
            self.audit(source, "otacheck_blocked", f"OTACHECK blocked: {error}", "WARN")

    def tick(self) -> None:
        with self.lock:
            if self._foreign_ota_session():
                return
            self._tick_serialized()

    def _tick_serialized(self) -> None:
        with firmware_library_lock(
                self.firmware_library_lock_path, exclusive=False, blocking=False) as acquired:
            if not acquired:
                return
            self._tick_with_firmware_library_lock()

    def _tick_with_firmware_library_lock(self) -> None:
        if self._firmware_library_lease_active():
            return
        if not self._ensure_connected():
            return
        if self.worker is not None and self.worker.is_alive():
            return
        if self._settle_completed_upload():
            return
        assert self.client is not None
        frame = self.client.poll_frame()
        if frame is not None:
            if frame.startswith(b"#.OTACHECK."):
                self._handle_update_check(frame)
            else:
                self.log("Ignored unsolicited frame: " + frame.decode("ascii", errors="replace"), "WARN")

        if self.manual_update_deadline is not None and time.monotonic() >= self.manual_update_deadline:
            self.manual_update_deadline = None
            self.phase = "IDLE"
            self.progress = None
            self.progress_text = "STM32 did not enter bootloader after update request"
            self.finished_at = time.monotonic()
            self.last_result = {
                "phase": "FAILED",
                "text": self.progress_text,
                "finished_at": self.finished_at,
                "source": "MANUAL",
            }
            if self._main_session is not None:
                self._main_session.fail('Manual update reset outcome unknown')
            self.log("Manual update request timed out waiting for OTACHECK", "WARN")
            self.audit("MANUAL", "update_check_timeout",
                       "Manual update request timed out waiting for OTACHECK", "WARN")

    def _settle_completed_upload(self) -> bool:
        """Make a confirmed result visible without blocking the next OTA setup."""
        with self.lock:
            if self.phase != "COMPLETE" or self._upload_active():
                return False
            if self.last_result is None:
                self.last_result = {
                    "phase": "COMPLETE",
                    "text": self.progress_text,
                    "finished_at": self.finished_at,
                }
            self.phase = "IDLE"
            return True

    def command(self, request: dict) -> dict:
        with self.lock:
            return self._command_serialized(request)

    def _command_serialized(self, request: dict) -> dict:
        if request.get('action') == 'info' and self._foreign_ota_session():
            return {'ok': False, 'error': 'Laser OTA owns transport; INFO postponed'}
        action = request.get("action")
        laser_library_actions = {'laser-promote': 'promote', 'laser-swap': 'swap', 'laser-delete': 'delete'}
        if action in laser_library_actions:
            if self.phase != 'IDLE' or self._upload_active() or self.manual_update_deadline is not None:
                return {'ok': False, 'error': 'Wait for OTA to become idle'}
            try:
                self.laser_jobs.change_firmware(laser_library_actions[action], request.get('path'))
            except (OSError, RuntimeError, ValueError) as error:
                return {'ok': False, 'error': str(error)}
            return {'ok': True}
        if action == 'laser-status':
            return self.laser_jobs.status()
        if action in ('laser-start', 'laser-recover'):
            if (self.client is None or self.phase != 'IDLE' or self._upload_active() or
                    self.manual_update_deadline is not None or self._firmware_library_lease_active() or
                    not self.device or self.device.get('mode') != 'APP' or self.device.get('firmware') != 0x10003):
                return {'ok': False, 'error': 'Integrated Main APP and idle OTA required'}
            try:
                return self.laser_jobs.start(recover=action == 'laser-recover')
            except (RuntimeError, OSError, ValueError) as error:
                return {'ok': False, 'error': str(error)}
        if action == "firmware-library-lease-acquire":
            return self._acquire_firmware_library_lease()
        if action == "firmware-library-lease-release":
            return self._release_firmware_library_lease(request.get("token"))
        if action == "auto-ota-set":
            return self._set_auto_ota_enabled(request.get("enabled"))
        if action == "notifications":
            return self._recent_audit(request.get("limit", 100))
        if action == "status":
            return self.status()
        if action == "info":
            with firmware_library_lock(
                    self.firmware_library_lock_path, exclusive=False,
                    blocking=False) as acquired:
                if not acquired or self._firmware_library_lease_active():
                    return {"ok": False, "error": "firmware library is being changed"}
                if self._upload_active():
                    return {"ok": False, "error": "OTA is active; INFO is blocked until it completes"}
                if not self._ensure_connected() or self.client is None:
                    return {"ok": False, "error": "OTA transport is disconnected"}
                try:
                    self.device = parse_info(self.client.info())
                    return self.status()
                except (OSError, OtaProtocolError) as error:
                    return {"ok": False, "error": str(error)}
        if action == "request-update":
            try:
                self._laser_ota_guard()
            except OtaProtocolError as error:
                return {'ok': False, 'error': str(error)}
            with firmware_library_lock(
                    self.firmware_library_lock_path, exclusive=False,
                    blocking=False) as acquired:
                if not acquired or self._firmware_library_lease_active():
                    return {"ok": False, "error": "firmware library is being changed"}
                if self._upload_active():
                    return {"ok": False, "error": "OTA is already active"}
                if not self._ensure_connected() or self.device is None:
                    return {"ok": False, "error": "OTA transport is disconnected"}
                if str(self.device.get("mode", "")).upper() != "APP":
                    return {"ok": False, "error": "STM32 must be running Application before requesting an update check"}
                firmware = self._select_firmware(self.device["board"])
                if firmware is None:
                    return {"ok": False, "error": "no compatible firmware for connected board"}
                try:
                    self._claim_main_session()
                    self.client.request(b"#.UPDCHECK.@", b"#.UPDCHECK.OK.")
                except (OSError, OtaProtocolError, RuntimeError) as error:
                    if self._main_session is not None:
                        self._main_session.fail(error)
                    return {"ok": False, "error": str(error)}
                self.firmware = firmware
                self.ota_source = "MANUAL"
                self.phase = "WAIT_OTACHECK"
                self.progress = None
                self.progress_text = "STM32 accepted update check; waiting for Bootloader OTACHECK"
                self.started_at = time.monotonic()
                self.finished_at = None
                self.last_result = None
                self.manual_update_deadline = time.monotonic() + 10.0
                self.log("Manual WebUI: STM32 accepted update check; waiting for OTACHECK", "INFO")
                self.audit("MANUAL", "update_check_requested",
                           "Manual WebUI: STM32 accepted update check; waiting for OTACHECK")
                return {"ok": True, "message": "STM32 accepted update check; waiting for Bootloader OTACHECK", "status": self.status()}
        if action == "upload":
            return {"ok": False, "error": "direct upload is disabled; request an STM32 update check first"}
        return {"ok": False, "error": "unknown action"}

    def serve(self) -> None:
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.socket_path.unlink()
        except FileNotFoundError:
            pass
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(str(self.socket_path))
        self.socket_path.chmod(0o660)
        server.listen(8)
        server.settimeout(0.1)
        self.log("otad ready; waiting for gateway PTY")
        try:
            while not self.stop_event.is_set():
                self.tick()
                try:
                    connection, _ = server.accept()
                except socket.timeout:
                    continue
                with connection:
                    connection.settimeout(2.0)
                    try:
                        request = recv_json_message(
                            connection,
                            max_bytes=MAX_CONTROL_MESSAGE_BYTES,
                        )
                        response = self.command(request)
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError,
                            OSError, socket.timeout) as error:
                        response = {"ok": False, "error": f"invalid request: {error}"}
                    try:
                        connection.sendall(json.dumps(response).encode("utf-8"))
                    except (BrokenPipeError, ConnectionResetError):
                        # A monitor refresh may time out while the daemon is
                        # servicing UART traffic.  Losing that client must
                        # never terminate the sole OTA PTY owner.
                        logging.getLogger("otad").debug(
                            "control client disconnected before response"
                        )
        finally:
            self._disconnect()
            server.close()
            try:
                self.socket_path.unlink()
            except FileNotFoundError:
                pass


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    OtaDaemon().serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
