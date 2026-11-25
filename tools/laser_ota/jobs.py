"""Small otad-owned laser job API; no Factory mode or systemd privilege helper."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from tools.ota_session import read_session
from .laser_ota import durable_json, validate_targets, NODES
from .library import LaserLibrary


class LaserJobs:
    def __init__(self, root):
        self.root = Path(root)
        self.library = LaserLibrary(self.root)
        self.home = self.library.home
        self.current = self.home / '.current-job.json'
        self.process = None

    @staticmethod
    def _read(path):
        try:
            if path.is_symlink():
                return None
            data = json.loads(path.read_text())
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    def _running(self, job):
        if self.process is not None and self.process.poll() is None:
            return True
        try:
            pid = job.get('pid')
            if type(pid) is not int or pid <= 0:
                return False
            command = Path(f'/proc/{pid}/cmdline').read_bytes()
            return b'laser_ota.py' in command and job['report'].encode() in command
        except (OSError, KeyError, TypeError):
            return False

    def status(self):
        job = self._read(self.current) or {}
        hold = read_session(self.root / '.ota-session.json')
        incomplete = (self.home / '.laser-ota-incomplete.json').exists()
        main_busy = bool(hold and hold.get('owner') == 'main')
        laser_hold = bool(hold and not main_busy)
        try:
            waiting = self.library.waiting()
            image = self.library.read_image(waiting)[1] if waiting else None
            if image:
                image['name'] = waiting.name
            image_error = None
        except (OSError, RuntimeError, ValueError) as error:
            image, image_error = None, str(error)
        running = self._running(job)
        report = self._read(Path(job['report'])) if job.get('report') else None
        progress = self._read(Path(job['progress'])) if job.get('progress') else None
        final = (report or {}).get('final_status') or {}
        nodes = (report or {}).get('nodes', [])
        if report and 'targets' in report:
            try:
                targets = validate_targets(report['targets'])
            except ValueError:
                targets = ()
            mask = (1 << len(targets)) - 1 if nodes == [n for n, _uid in targets] else 0
        else:
            # Keep completed reports from the fixed-Node-ID firmware readable.
            old_nodes = (isinstance(nodes, list) and bool(nodes) and
                         all(type(n) is int and n in NODES for n in nodes) and
                         len(nodes) == len(set(nodes)))
            mask = sum(1 << NODES.index(n) for n in nodes) if old_nodes else 0
        verified = bool(report and report.get('phase') == 'ALL_NODES_VERIFIED' and mask and
                        report.get('image') == job.get('image') and final.get('done') == mask and
                        final.get('minimum_written') == report.get('image_bytes') and
                        final.get('failed') == 0 and not incomplete and not hold and not running)
        return {'ok': True, 'running': running, 'state': 'RUNNING' if running else
                'COMPLETE' if verified else 'BLOCKED' if main_busy else 'RECOVERY_REQUIRED' if incomplete or laser_hold else
                'FAILED' if job else 'IDLE', 'target_policy': 'all-online',
                'recovery_required': bool(incomplete or laser_hold), 'ota_busy': bool(hold or running), 'progress': progress,
                'report': report, 'image': image, 'image_error': image_error}

    def change_firmware(self, action, name):
        # Called by otad, which already serializes selection changes and job starts.
        self.root.mkdir(parents=True, exist_ok=True)
        with (self.root / '.ota-session.lock').open('a+') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError('OTA owns firmware inventory') from error
            state = self.status()
            if state['ota_busy'] or state['recovery_required']:
                raise RuntimeError('OTA active or recovery required; firmware unchanged')
            self.library.change(action, name)

    def start(self, *, recover=False):
        status = self.status()
        if status['running'] or (status['recovery_required'] and not recover):
            raise RuntimeError('Another OTA is active or requires recovery')
        record = read_session(self.root / '.ota-session.json')
        if record and record.get('owner') != 'laser':
            raise RuntimeError('Main OTA owns the session')
        waiting = self.library.waiting()
        if not waiting:
            raise RuntimeError('Select a waiting Laser APP2 firmware first')
        image, info = self.library.read_image(waiting)
        self.home.mkdir(parents=True, exist_ok=True)
        ident = str(time.time_ns())
        report, progress = self.home / (ident + '.report.json'), self.home / (ident + '.progress.json')
        # The child reads immutable job bytes, never the mutable upload slot.
        snapshot = self.home / (ident + '.app.bin')
        with snapshot.open('xb') as stream:
            stream.write(image)
            stream.flush()
            os.fsync(stream.fileno())
        command = [sys.executable, str(Path(__file__).with_name('laser_ota.py').resolve()),
                   '--image', str(snapshot), '--firmware-name', waiting.name, '--report', str(report),
                   '--progress-file', str(progress), '--flash']
        if recover:
            command.append('--recover-incomplete')
        job = {'started': time.time(), 'image': info['sha256'], 'report': str(report),
               'progress': str(progress), 'pid': None, 'target_policy': 'all-online'}
        durable_json(self.current, job)
        with (self.home / (ident + '.log')).open('ab') as output:
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output,
                                            stderr=subprocess.STDOUT, start_new_session=True)
        job['pid'] = self.process.pid
        durable_json(self.current, job)
        return {'ok': True, 'state': 'RUNNING', 'target_policy': 'all-online'}
