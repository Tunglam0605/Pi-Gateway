"""Pi orchestration for integrated Main: one OTA, all online managed lasers.

No Controller stop/start, no Auto OTA setting changes, no new CAN engine.
F407 discovers and freezes targets on CH7. An interrupted session
retains both the original node journal and Pi traffic hold until recovery.
"""
from __future__ import annotations

import json
from pathlib import Path
import socket
import time

from tools.ota_session import OtaSession
from . import laser_ota as local
from .library import LaserLibrary


def otad_status():
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(5)
        client.connect('/run/b300/otad.sock')
        client.sendall(b'{"action":"status"}')
        client.shutdown(socket.SHUT_WR)
        data = bytearray()
        while len(data) <= 65536:
            chunk = client.recv(8192)
            if not chunk:
                return json.loads(data)
            data.extend(chunk)
    raise RuntimeError('otad status exceeds bound')


def validate_main(status):
    device = status.get('device') or {}
    if not (status.get('ota_session_protocol') == 1 and status.get('connected') and status.get('phase') == 'IDLE' and
            device.get('mode') == 'APP' and device.get('firmware') == 0x10003):
        raise RuntimeError('Integrated Main must be connected, APP and otad IDLE')
    return status


def await_session_gate(session, phase, *, path=Path('/run/b300/gateway-status.json'), timeout=3):
    deadline = time.monotonic() + timeout
    while True:
        session.assert_owned('laser')
        gateway = json.loads(path.read_text())
        arb = gateway.get('arbitration') or {}
        owner = arb.get('ota_session') or {}
        if (arb.get('ota_session_protocol') == 1 and owner.get('owner') == 'laser' and
                owner.get('phase') == phase):
            return
        if time.monotonic() >= deadline:
            raise RuntimeError('Gateway has not confirmed the Pi OTA session gate')
        time.sleep(.1)


def await_uart_idle(timeout=5, *, closed=False, path=Path('/run/b300/gateway-status.json')):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        gateway = json.loads(path.read_text())
        modes = (gateway.get('arbitration') or {}).get('active_modes', [])
        ch7 = gateway.get('channels', {}).get('laser_ota', {})
        if 'ota' not in modes and (not closed or
                ('laser_ota' not in modes and not ch7.get('client_connected'))):
            return
        time.sleep(.1)
    raise RuntimeError('Main OTA UART ownership has not cleared')


def run_main_session(args, image):
    local.validate_image(image)
    recovery = bool(getattr(args, 'recover_incomplete', False))
    if recovery and not (local.INCOMPLETE.exists() or (local.ROOT / '.ota-session.json').exists()):
        raise RuntimeError('No incomplete OTA session to recover')
    session = OtaSession(local.ROOT / '.ota-session.json')
    session.claim('laser', recover=recovery)
    flash_complete = False
    try:
        validate_main(otad_status())
        await_uart_idle()
        targets = None
        image_hash = local.validate_image(image)['sha256']
        if recovery:
            if local.INCOMPLETE.exists():
                record = json.loads(local.INCOMPLETE.read_text())
                targets = local.recovery_targets(record, image_hash)
            elif session.record.get('nodes'):
                targets = local.recovery_targets(session.record, image_hash)
            elif session.record.get('image') and session.record['image'] != image_hash:
                raise RuntimeError('Recovery requires the original firmware image')
        session.activate(image_hash=image_hash)
        await_session_gate(session, 'active')
        mask = local.flash(args, image, targets, session=session)
        flash_complete = True
        result = json.loads(args.report.read_text())
        final = result.get('final_status') or {}
        if (result.get('phase') != 'ALL_NODES_VERIFIED' or final.get('done') != mask or
                final.get('failed') != 0 or final.get('minimum_written') != len(image) or
                local.INCOMPLETE.exists()):
            raise RuntimeError('Laser result not fully verified; keep Pi hold')
        # local.flash confirms the matching STM CLOSE before returning. The
        # session record keeps VDA gated across Gateway's earlier CLOSE TX.
        await_uart_idle(closed=True)
        session.complete()
        try:
            name = getattr(args, 'firmware_name', None) or f"laser-{result['crc32']}.app.bin"
            LaserLibrary(local.ROOT).archive(name, image)
        except (OSError, RuntimeError, ValueError) as error:
            print(f'Laser OTA completed, but backup failed: {error}', flush=True)
    except BaseException as error:
        if not recovery and not flash_complete and not local.INCOMPLETE.exists():
            # BEGIN is never sent before the durable laser journal. An
            # admission failure with no journal is safe to cancel, provided
            # Gateway also confirms no outstanding CH7 owner/client.
            try:
                await_uart_idle(closed=True)
            except BaseException:
                session.fail(error)
            else:
                session.complete()
        else:
            session.fail(error)
        raise
    finally:
        session.close()
