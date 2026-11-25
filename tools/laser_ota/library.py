"""Separate APP2 firmware storage for the laser OTA job owner."""
from pathlib import Path
import os
import re
import tempfile

from .laser_ota import APP_MAX, sync_directory, validate_image


class LaserLibrary:
    def __init__(self, root):
        self.home = Path(root) / 'laser-canopen-ota'
        self.uploads = self.home / 'uploads'
        self.firmware = self.home / 'firmware'
        self.backup = self.home / 'backup'
        self.legacy_image = self.home / 'firmware.app.bin'

    @staticmethod
    def filename(name):
        if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_. -]{0,119}', name)
                or not name.lower().endswith('.bin')):
            raise ValueError('Expected a valid Laser APP2 .bin filename')
        return name

    def _directory(self, path, *, create=False):
        if self.home.is_symlink() or path.is_symlink():
            raise ValueError('Laser firmware directories must not be symlinks')
        if create:
            path.mkdir(parents=True, exist_ok=True)
        return path.is_dir()

    def _files(self, directory):
        if not self._directory(directory):
            return []
        return sorted(p for p in directory.iterdir() if not p.is_symlink()
                      and p.is_file() and p.suffix.lower() == '.bin')

    def waiting(self):
        files = self._files(self.firmware)
        if len(files) > 1:
            raise RuntimeError('Laser firmware directory has more than one waiting image')
        if files:
            return files[0]
        if self.legacy_image.is_file() and not self.legacy_image.is_symlink():
            return self.legacy_image
        return None

    @staticmethod
    def read_image(path):
        with path.open('rb') as stream:
            image = stream.read(APP_MAX + 1)
        return image, validate_image(image)

    @staticmethod
    def _entry(path, info=None):
        attributes = path.stat()
        result = {'name': path.name, 'path': path.name,
                  'size': attributes.st_size, 'modified': int(attributes.st_mtime)}
        if info:
            result.update(info)
        return result

    def status(self, *, allowed):
        waiting = self.waiting()
        return {
            'ok': True,
            'upload_directory': str(self.uploads),
            'firmware_directory': str(waiting.parent if waiting else self.firmware),
            'backup_directory': str(self.backup),
            'uploads': [self._entry(path) for path in self._files(self.uploads)],
            'firmware': [self._entry(waiting)] if waiting else [],
            'backups': [self._entry(path) for path in self._files(self.backup)],
            'swap_allowed': allowed,
            'promote_allowed': allowed,
        }

    def _save(self, directory, name, image):
        name = self.filename(name)
        info = validate_image(image)
        self._directory(directory, create=True)
        target = directory / name
        fd, temporary = tempfile.mkstemp(prefix='.app2-', dir=directory)
        temporary = Path(temporary)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(image)
                stream.flush()
                os.fsync(stream.fileno())
            for candidate in (target, directory / f'{target.stem[:51]}-{info["sha256"]}.bin'):
                try:
                    os.link(temporary, candidate)
                except FileExistsError:
                    if (not candidate.is_symlink() and candidate.is_file()
                            and candidate.stat().st_size == len(image)
                            and candidate.read_bytes() == image):
                        return self._entry(candidate, info)
                else:
                    sync_directory(directory)
                    return self._entry(candidate, info)
            raise RuntimeError('Laser firmware filename conflicts with an existing file')
        finally:
            temporary.unlink(missing_ok=True)

    def stage(self, name, image):
        return self._save(self.uploads, name, image)

    def archive(self, name, image):
        return self._save(self.backup, name, image)

    def change(self, action, name):
        name = self.filename(name)
        directory = self.uploads if action == 'promote' else self.backup
        source = directory / name
        if not self._directory(directory) or source.is_symlink() or not source.is_file():
            raise ValueError('Selected Laser firmware file does not exist')
        if action == 'delete':
            source.unlink()
            sync_directory(directory)
            return
        self.read_image(source)
        current = self.waiting()
        self._directory(self.firmware, create=True)
        target = self.firmware / name
        if current:
            previous, _ = self.read_image(current)
            self.archive(current.name, previous)
        if current and current != target:
            current.unlink()
            sync_directory(current.parent)
        try:
            os.replace(source, target)
        except OSError:
            if current and current != target:
                self._save(current.parent, current.name, previous)
            raise
        sync_directory(directory)
        sync_directory(self.firmware)
