"""Safe persistence and service operations for the gateway configuration TUI."""

from __future__ import annotations

import contextlib
import os
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Iterator

from gateway.config import load_raw_yaml, normalize_config, validate_config
try:
    from .control_socket import request_json
except ImportError:  # Running tools/gconfig.py directly adds tools/ to sys.path.
    from control_socket import request_json


class GconfigBackend:
    def __init__(self, config_path: str | Path, service: str = "gatewayd", otad_socket: str = "/run/b300/otad.sock") -> None:
        self.path = Path(config_path)
        if service != "gatewayd":
            raise ValueError("only gatewayd may be managed")
        self.service = service
        self.otad_socket = Path(otad_socket)

    def load(self) -> dict:
        return load_raw_yaml(self.path)

    def load_text(self) -> str:
        """Return the operator-authored YAML unchanged, including comments."""
        return self.path.read_text(encoding="utf-8")

    @staticmethod
    def parse_yaml_text(text: str):
        """Parse and validate editable YAML without discarding its comments."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("YAML configuration must not be empty")
        try:
            import yaml
        except ImportError as error:  # pragma: no cover
            raise RuntimeError("PyYAML is required") from error
        try:
            loaded = yaml.safe_load(text)
        except yaml.YAMLError as error:
            raise ValueError(f"invalid YAML: {error}") from error
        if not isinstance(loaded, dict):
            raise ValueError("YAML root must be a mapping/object")
        raw = dict(loaded)
        normalized = normalize_config(raw)
        config = validate_config(normalized, source_version=int(raw.get("version", 1)))
        return raw, normalized, config

    @staticmethod
    def dump_canonical(candidate: dict) -> bytes:
        try:
            import yaml
        except ImportError as error:  # pragma: no cover
            raise RuntimeError("PyYAML is required") from error
        return yaml.safe_dump(candidate, allow_unicode=True, sort_keys=False).encode("utf-8")

    @contextlib.contextmanager
    def lock(self) -> Iterator[None]:
        """Advisory lock without ever removing another process' lock file."""
        try:
            import fcntl
        except ImportError:  # Windows unit tests: no process lock available.
            yield
            return
        lock_path = self.path if self.path.exists() else self.path.with_suffix(self.path.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with lock_path.open("a+b") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _backup(self, original: bytes) -> Path:
        directory = self.path.parent / "gateway-backups"
        directory.mkdir(mode=0o750, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        target = directory / f"{self.path.name}.{stamp}.bak"
        target.write_bytes(original)
        backups = sorted(directory.glob(f"{self.path.name}.*.bak"), key=lambda item: item.stat().st_mtime, reverse=True)
        for stale in backups[20:]:
            stale.unlink()
        return target

    def save(self, candidate: dict) -> Path:
        validate_config(candidate)
        payload = self.dump_canonical(candidate)
        return self._save_payload(payload)

    def _save_payload(self, payload: bytes) -> Path:
        with self.lock():
            original = self.path.read_bytes() if self.path.exists() else b""
            backup = self._backup(original)
            fd, temporary = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.path.parent))
            try:
                with os.fdopen(fd, "wb") as output:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                os.replace(temporary, self.path)
                if hasattr(os, "O_DIRECTORY"):
                    directory_fd = os.open(str(self.path.parent), os.O_DIRECTORY)
                    try:
                        os.fsync(directory_fd)
                    finally:
                        os.close(directory_fd)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
        return backup

    def save_yaml_text(self, text: str) -> tuple[Path, object]:
        """Atomically save validated YAML while retaining comments and layout."""
        _raw, _normalized, config = self.parse_yaml_text(text)
        return self._save_payload(text.encode("utf-8")), config

    def otad_status(self, timeout: float = 2.0) -> dict | None:
        if not self.otad_socket.exists():
            return None
        try:
            return request_json(self.otad_socket, {"action": "status"}, timeout=timeout)
        except (OSError, ValueError):
            return None

    def _run_systemctl(self, operation: str, timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
        if operation not in {"restart", "is-active"}:
            raise ValueError("unsupported service operation")
        # Never prompt inside curses.  Root runs directly; an operator needs a
        # narrowly configured passwordless sudo rule or sees a clear failure.
        is_root = getattr(os, "geteuid", lambda: 1)() == 0
        command = (["systemctl"] if is_root else ["sudo", "-n", "systemctl"]) + [operation, self.service]
        return subprocess.run(command, text=True, capture_output=True, timeout=timeout, check=False)

    def apply(self, candidate: dict, expected_paths: tuple[str, ...]) -> tuple[bool, str]:
        validate_config(candidate)
        return self._apply_payload(self.dump_canonical(candidate), expected_paths)

    def apply_yaml_text(self, text: str) -> tuple[bool, str]:
        """Save operator YAML verbatim, then restart only when OTA is idle."""
        _raw, _normalized, config = self.parse_yaml_text(text)
        return self._apply_payload(text.encode("utf-8"), config.expected_virtual_paths)

    def _apply_payload(self, payload: bytes, expected_paths: tuple[str, ...]) -> tuple[bool, str]:
        status = self.otad_status()
        if status and status.get("phase") in {"PRECHECK", "BOOTLOADER", "TRANSFER", "APP_CHECK"}:
            return False, "otad is active; gatewayd was not restarted"
        backup = self._save_payload(payload)
        try:
            restart = self._run_systemctl("restart")
        except (OSError, subprocess.TimeoutExpired) as error:
            return False, f"saved; cannot restart gatewayd: {error}"
        if restart.returncode == 0:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                active = self._run_systemctl("is-active", timeout=2.0)
                if active.returncode == 0 and all(Path(path).exists() for path in expected_paths):
                    return True, "saved and gatewayd is healthy"
                time.sleep(0.25)
        # Restore the exact bytes from before save, then make one best-effort restart.
        with self.lock():
            self.path.write_bytes(backup.read_bytes())
        try:
            self._run_systemctl("restart")
        except (OSError, subprocess.TimeoutExpired):
            pass
        detail = (restart.stderr or restart.stdout or "service restart or health check failed").strip()
        return False, f"apply failed ({detail}); exact previous configuration was restored"

    def rollback_latest(self) -> Path:
        directory = self.path.parent / "gateway-backups"
        backups = sorted(directory.glob(f"{self.path.name}.*.bak"), key=lambda item: item.stat().st_mtime, reverse=True)
        if not backups:
            raise FileNotFoundError("no gateway configuration backup exists")
        with self.lock():
            self.path.write_bytes(backups[0].read_bytes())
        return backups[0]
