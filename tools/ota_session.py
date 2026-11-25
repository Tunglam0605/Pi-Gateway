"""Durable Pi-side ownership shared by Main OTA, laser OTA and UART routing.

The flock serializes cooperating writers. The record survives their death so
an interrupted flash cannot resume vehicle traffic merely because a PID exited.
Gateway reads only session metadata; firmware and commands remain opaque.
"""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import secrets
import time


def session_path() -> Path:
    return Path(os.environ.get('B300_OTA_HOME', str(Path.home() / 'B300_OTA'))) / '.ota-session.json'


def read_session(path: Path) -> dict | None:
    try:
        if path.is_symlink():
            raise ValueError('session symlink')
        record = json.loads(path.read_text())
        if (record.get('owner') not in ('main', 'laser') or
                record.get('phase') not in ('discovering', 'quiescing', 'active', 'recovery_required') or
                not isinstance(record.get('token'), str)):
            raise ValueError('invalid session')
        return record
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, AttributeError):
        return {'owner': 'unknown', 'phase': 'recovery_required'}


def session_epoch(path: Path) -> str | None:
    # Survives session removal: queued commands from before an OTA must not
    # become eligible simply because the session has already completed.
    try:
        return path.with_name(path.name + '.epoch').read_text()[:128]
    except FileNotFoundError:
        return None
    except OSError:
        return 'unreadable'


def session_allows(path: Path, channel: str) -> bool:
    record = read_session(path)
    if record is None:
        return channel != 'laser_ota'
    owner, phase = record['owner'], record['phase']
    if channel in ('ota', 'laser_ota'):
        return channel == {'main': 'ota', 'laser': 'laser_ota'}.get(owner)
    return owner == 'laser' and (phase == 'discovering' or (phase == 'quiescing' and channel == 'service'))


class OtaSession:
    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path is not None else session_path()
        self.fd = None
        self.record = None

    def _sync_parent(self):
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def _atomic_write(self, path, data):
        temporary = path.with_name(path.name + '.' + self.record['token'] + '.tmp')
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'w') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            self._sync_parent()
        finally:
            temporary.unlink(missing_ok=True)

    def _save(self):
        self._atomic_write(self.path.with_name(self.path.name + '.epoch'), secrets.token_hex(16))
        self._atomic_write(self.path, json.dumps(self.record, indent=2))

    def claim(self, owner: str, *, recover=False):
        if owner not in ('main', 'laser') or self.fd is not None:
            raise ValueError('invalid OTA session claim')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = os.open(self.path.with_suffix('.lock'), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("Another OTA session is active") from error
            previous = read_session(self.path)
            if previous and not (recover and previous['owner'] == owner):
                raise RuntimeError('OTA session busy or recovery required')
            self.record = dict(previous or {}, owner=owner, token=secrets.token_hex(16),
                               phase='recovery_required' if previous else ('discovering' if owner == 'laser' else 'active'),
                               started=time.time())
            self._save()
        except BaseException:
            self.close()
            raise
        return self

    def assert_owned(self, owner):
        record = read_session(self.path)
        if (self.fd is None or not self.record or not record or
                record.get('token') != self.record['token'] or record['owner'] != owner):
            raise RuntimeError('OTA ownership lost')

    def quiesce(self):
        self.assert_owned("laser")
        self.record.update(phase="quiescing")
        self._save()

    def activate(self, *, nodes=None, image_hash=None, targets=None):
        self.assert_owned(self.record['owner'])
        self.record.update(phase='active')
        if image_hash is not None:
            self.record['image'] = image_hash
        if nodes is not None:
            self.record['nodes'] = list(nodes)
        if targets is not None:
            self.record['targets'] = list(targets)
        self._save()

    def fail(self, reason):
        self.assert_owned(self.record['owner'])
        self.record.update(phase='recovery_required', error=str(reason))
        self._save()

    def complete(self):
        """Caller must verify target completion and transport CLOSE first."""
        self.assert_owned(self.record['owner'])
        self._atomic_write(self.path.with_name(self.path.name + '.epoch'), secrets.token_hex(16))
        self.path.unlink()
        self._sync_parent()

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None
