#!/usr/bin/env python3
"""Add CH7/CH8 to the original Pi setup, preserving vehicle UART and WebUI auth.

Default is a read-only plan. --apply installs a new release with a rollback
snapshot. The install wrapper can pause and restore an active Controller.
The updater never opens Service mode or flashes an MCU.
"""
from __future__ import annotations

import argparse
import copy
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import pwd
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import yaml
from gateway.config import validate_config, normalize_config
from tools.control_socket import request_json
from tools.ota_session import read_session

SERVICES = ('gatewayd', 'otad', 'b300-webui')


def merged_config(original, *, retire_factory=False, with_watch=False, uart=None, link=None):
    result = copy.deepcopy(original)
    if result.get('version') != 2:
        raise ValueError('The original Gateway schema version 2 is required')
    if retire_factory:
        candidate = result['channels'].get('factory')
        if candidate and candidate.get('channel_id') == 6:
            del result['channels']['factory']
    result.setdefault('protocols', {}).setdefault('mux_v1',
        {'type': 'mux_v1', 'protected': False, 'label': 'B300 MUX V1', 'max_payload': 480})
    channels = [
        ('laser_ota', 7, 'tty-laser-ota', 150, 'Laser CANopen OTA'),
        ('service', 8, 'tty-service', 254, 'CH8 Service'),
    ]
    if with_watch:
        channels.append(('watch', 5, 'tty-watch', 30, 'Watch'))
    for name, ident, port, priority, label in channels:
        for existing, channel in result['channels'].items():
            if (channel.get('channel_id') == ident or channel.get('virtual_port') == port) and existing != name:
                raise ValueError(f'Reserved CH{ident} conflicts with {existing}')
        current = result['channels'].get(name)
        if current and (current.get('channel_id') != ident or current.get('virtual_port') != port):
            raise ValueError(f'Existing {name} differs from the integrated contract')
        if name == 'watch' and current:
            current['enabled'] = True
        else:
            result['channels'][name] = dict(enabled=True, protected=ident == 7,
                label=label, driver='stm32_uart', protocol='mux_v1', channel_id=ident,
                virtual_port=port, priority=priority, blocked_by=['ota'])
    if uart:
        result['drivers']['stm32_uart']['connection']['port'] = uart
    if link:
        result['drivers']['stm32_uart']['label'] = f'Main STM32 {link.upper()}'
    validate_config(normalize_config(result))
    return result


def run(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


def active(name):
    return subprocess.run(['systemctl', 'is-active', name], capture_output=True, text=True).stdout.strip() == 'active'


def verify(home):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            status = request_json('/run/b300/otad.sock', {'action': 'status'}, timeout=2)
            gateway = json.loads(Path('/run/b300/gateway-status.json').read_text())
            if (all(active(name) for name in SERVICES) and status.get('ota_session_protocol') == 1 and
                    status.get('phase') == 'IDLE' and (status.get('device') or {}).get('mode') == 'APP' and
                    (gateway.get('arbitration') or {}).get('ota_session_protocol') == 1 and
                    all(Path('/run/b300/' + p).is_symlink() for p in ('tty-ota','tty-vda','tty-laser-ota','tty-service'))):
                return status
        except (OSError, ValueError):
            pass
        time.sleep(.5)
    raise RuntimeError('New services/Main/virtual ports did not pass verification')


def apply(args, config):
    if os.geteuid() != 0:
        raise RuntimeError('--apply requires sudo')
    account = pwd.getpwnam(args.user)
    home = Path(account.pw_dir) / 'B300_OTA'
    controller = 'Agv_Controller.service'
    controller_running = active(controller)
    if controller_running and not args.manage_controller:
        raise RuntimeError('Installation requires an idle maintenance window; Controller was left unchanged')
    previous_status = request_json('/run/b300/otad.sock', {'action': 'status'})
    if previous_status.get('phase') != 'IDLE' or (previous_status.get('device') or {}).get('mode') != 'APP':
        raise RuntimeError('Main must be APP with OTA idle before installing')
    gateway = json.loads(Path('/run/b300/gateway-status.json').read_text())
    if (gateway.get('arbitration') or {}).get('active_modes'):
        raise RuntimeError('An existing transport session is active')
    if read_session(home / '.ota-session.json') or (home/'laser-canopen-ota/.laser-ota-incomplete.json').exists():
        raise RuntimeError('Complete OTA recovery before installation')
    stamp = datetime.now(ZoneInfo('Asia/Bangkok')).strftime('%Y%m%d-%H%M%S')
    backup = Path(account.pw_dir) / 'b300-pi-backups' / ('nas-integrated-' + stamp)
    backup.mkdir(parents=True, mode=0o700)
    release = args.root.parent / (args.root.name + '-releases') / ('nas-integrated-' + stamp)
    old_target = os.readlink(args.root) if args.root.is_symlink() else None
    states = {name: active(name) for name in SERVICES}
    saved_units = backup/'units';saved_units.mkdir()
    for name in SERVICES:
        path = Path('/etc/systemd/system') / (name + '.service')
        if path.exists():
            shutil.copy2(path, saved_units/path.name)
    new_link = args.root.with_name(args.root.name + '.new')
    service_launcher = Path('/usr/local/bin/service-check')
    if service_launcher.exists():
        shutil.copy2(service_launcher, backup/'service-check-launcher')
    launcher = Path('/usr/local/bin/agvctl2')
    if launcher.exists():
        shutil.copy2(launcher, backup/'agvctl2-launcher')
    moves = []
    retired_states = {}
    # This existing API also works on the original NAS/legacy daemon. It
    # atomically refuses active Main OTA and suspends automatic/manual starts
    # until we stop that daemon immediately below (well within its 10s lease).
    lease = None
    services_touched = False
    controller_stopped = False
    try:
        if controller_running:
            controller_stopped = True
            run('systemctl', 'stop', controller)
        lease = request_json('/run/b300/otad.sock', {'action':'firmware-library-lease-acquire'})
        if not lease.get('ok'):
            raise RuntimeError('Existing otad refused the installation lease')
        gateway = json.loads(Path('/run/b300/gateway-status.json').read_text())
        arb = gateway.get('arbitration') or {}
        if (arb.get('active_modes') or arb.get('factory_gate', 'normal') != 'normal' or
                gateway.get('channels',{}).get('laser_ota',{}).get('client_connected')):
            raise RuntimeError('Transport acquired by another operation')
        # Stop the old OTA owner first, before its admission lease expires.
        services_touched = True
        for name in ('otad', 'gatewayd', 'b300-webui'):
            run('systemctl', 'stop', name)
        # Preserve all relevant systemd drop-ins and auth; never print credentials.
        with tarfile.open(backup/'configuration-before.tar.gz', 'w:gz') as tar:
            for path in (Path('/etc/b300'), Path('/etc/systemd/system'), Path('/etc/sudoers.d'), args.root.resolve()):
                tar.add(path, arcname=str(path).lstrip('/'))
        shutil.copytree(args.source, release, ignore=shutil.ignore_patterns('.git','__pycache__','*.pyc','tests','Objects'))
        (release/'gateway.yaml').write_text(yaml.safe_dump(config, sort_keys=False))
        for path in [release, *release.rglob('*')]:
            os.chown(path, account.pw_uid, account.pw_gid)

        if args.retire_factory:
            for path in sorted(Path('/etc/systemd/system').glob('b300-factory*.service')):
                retired_states[path.name] = {'active': active(path.name),
                    'enabled': subprocess.run(['systemctl','is-enabled',path.name],capture_output=True,text=True).stdout.strip() == 'enabled'}
                run('systemctl', 'disable', '--now', path.name)
                destination = backup/path.name
                shutil.move(path, destination);moves.append((str(path),str(destination)))
            patterns = ('gatewayd.service.d/*factory*.conf', 'b300-webui.service.d/*factory*.conf',
                        'Agv_Controller.service.d/*laser-ota-vda-hold*.conf')
            for pattern in patterns:
                for path in sorted(Path('/etc/systemd/system').glob(pattern)):
                    destination = backup/'drop-ins'/path.parent.name/path.name
                    destination.parent.mkdir(parents=True,exist_ok=True)
                    shutil.move(path,destination);moves.append((str(path),str(destination)))
        if old_target is None:
            original = args.root.with_name(args.root.name + '.before-' + stamp)
            args.root.rename(original)
            old_target = str(original)
        new_link.symlink_to(release)
        os.replace(new_link,args.root)
        original_prefix = '/home/admin/TungLamvsOTA-B300/software/raspberry-pi-gateway'
        for name in SERVICES:
            text = (release/'systemd'/(name+'.service')).read_text().replace(original_prefix,str(args.root))
            text = text.replace('/home/admin/B300_OTA',str(home)).replace('User=admin','User='+args.user).replace('Group=admin','Group='+args.user)
            text = text.replace('[Service]','[Service]\nEnvironment=B300_OTA_HOME='+str(home),1)
            (Path('/etc/systemd/system')/(name+'.service')).write_text(text)
        launcher.write_text('#!/bin/sh\nexec env PYTHONPATH='+shlex.quote(str(args.root))+' /usr/bin/python3 -m agvctl2 "$@"\n')
        launcher.chmod(0o755)
        shutil.copy2(release/'tools/service-check', service_launcher)
        service_launcher.chmod(0o755)
        run('systemctl','daemon-reload')
        for name in SERVICES:
            run('systemctl','start',name)
        result = verify(home)
        if args.retire_factory:
            for name in ('.factory-firmware-source.json','.factory-test-variant.json','mode-images'):
                path=home/name
                if path.exists():
                    destination=backup/name
                    shutil.move(path,destination);moves.append((str(path),str(destination)))
        record={'release':str(release),'previous_target':old_target,'root':str(args.root),
                'states_before':states,'retired':moves,'retired_service_states':retired_states,'main_mode':result['device']['mode']}
        (backup/'restore.json').write_text(json.dumps(record,indent=2))
        for path in [backup,*backup.rglob('*')]:
            os.chown(path,account.pw_uid,account.pw_gid)
        if controller_stopped:
            run('systemctl', 'start', controller)
        print(json.dumps({'ok':True,'release':str(release),'backup':str(backup),
                          'controller_started':controller_stopped,'mcu_flashed':False},indent=2))
        controller_stopped = False
    except BaseException:
        if not services_touched:
            raise
        for name in reversed(SERVICES):
            subprocess.run(['systemctl','stop',name],capture_output=True)
        if old_target:
            new_link.unlink(missing_ok=True);new_link.symlink_to(old_target);os.replace(new_link,args.root)
        for name in SERVICES:
            saved=saved_units/(name+'.service')
            if saved.exists():shutil.copy2(saved,Path('/etc/systemd/system')/saved.name)
        for original,saved in reversed(moves):
            if Path(saved).exists():
                Path(original).parent.mkdir(parents=True,exist_ok=True);shutil.move(saved,original)
        if (backup/'service-check-launcher').exists():
            shutil.copy2(backup/'service-check-launcher', service_launcher)
        else:
            service_launcher.unlink(missing_ok=True)
        if (backup/'agvctl2-launcher').exists():
            shutil.copy2(backup/'agvctl2-launcher',launcher)
        else:
            launcher.unlink(missing_ok=True)
        subprocess.run(['systemctl','daemon-reload'],capture_output=True)
        for name in SERVICES:
            if states[name]:subprocess.run(['systemctl','start',name],capture_output=True)
        for name,state in retired_states.items():
            if state['enabled']:subprocess.run(['systemctl','enable',name],capture_output=True)
            if state['active']:subprocess.run(['systemctl','start',name],capture_output=True)
        raise
    finally:
        # If a refusal happened before otad stopped, release its reservation.
        if lease and lease.get('ok') and active('otad'):
            try:
                request_json('/run/b300/otad.sock', {'action':'firmware-library-lease-release','token':lease.get('token')})
            except (OSError,ValueError):
                pass
        if controller_stopped:
            run('systemctl', 'start', controller)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,default=Path(__file__).resolve().parents[1])
    parser.add_argument('--root',type=Path,default=Path('/opt/b300-gateway'))
    parser.add_argument('--user',default='admin')
    parser.add_argument('--retire-factory',action='store_true')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--manage-controller',action='store_true')
    parser.add_argument('--with-watch',action='store_true')
    parser.add_argument('--uart')
    parser.add_argument('--link',choices=('uart','rs485'))
    args=parser.parse_args()
    current=yaml.safe_load((args.root/'gateway.yaml').read_text())
    candidate=merged_config(current,retire_factory=args.retire_factory,with_watch=args.with_watch,
                            uart=args.uart,link=args.link)
    print(json.dumps({'uart':candidate['drivers']['stm32_uart']['connection']['port'],
                      'channels':{name:channel.get('channel_id') for name,channel in candidate['channels'].items()},
                      'apply':args.apply},indent=2))
    if args.apply:
        if os.geteuid() != 0:
            raise RuntimeError('--apply requires sudo')
        account=pwd.getpwnam(args.user)
        home=Path(account.pw_dir)/'B300_OTA'
        lock_path=home/'.ota-session.lock'
        with lock_path.open('a+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            os.fchown(lock.fileno(),account.pw_uid,account.pw_gid)
            os.fchmod(lock.fileno(),0o600)
            legacy=home/'laser-canopen-ota';legacy.mkdir(exist_ok=True)
            os.chown(legacy,account.pw_uid,account.pw_gid)
            with (legacy/'.laser-ota-multi.lock').open('a+') as old_lock:
                fcntl.flock(old_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                os.fchown(old_lock.fileno(),account.pw_uid,account.pw_gid)
                os.fchmod(old_lock.fileno(),0o600)
                apply(args,candidate)


if __name__=='__main__':
    main()
