#!/usr/bin/env python3
"""Integrated Main CH7 OTA client: Pi streams one APP2 image to all online lasers.

F407 remains the SDO master. The Pi session coordinator owns routing; this
module only validates and transfers the established 448-byte L7/L8 protocol.
"""
from __future__ import annotations
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import select
import sys
import socket
import struct
import termios
import time
import tty
import zlib

NODES=(1,11,21,22,31,32,41,42,51,52)
APP_BASE=0x08002000
APP_MAX=0x1c800
BLOCK=3584
CHUNK=448
ROOT=Path(os.environ.get("B300_OTA_HOME", str(Path.home() / "B300_OTA")))
INCOMPLETE=ROOT/"laser-canopen-ota"/".laser-ota-incomplete.json"
LOCK=ROOT/"laser-canopen-ota"/".laser-ota-multi.lock"
PTY=Path("/run/b300/tty-laser-ota")

def crc16(data:bytes)->int:
    crc=0xffff
    for b in data:
        crc ^= b<<8
        for _ in range(8):
            crc=((crc<<1) ^ (0x1021 if crc & 0x8000 else 0)) & 0xffff
    return crc

def l7(kind:int,token:int,payload:bytes=b"")->bytes:
    if not 1<=token<=0xffffffff or len(payload)>8:raise ValueError("L7")
    raw=struct.pack("<2sBBBBIH8s",b"L7",1,kind,0,len(payload),
                    token,0,payload.ljust(8,b"\0"))
    return raw+struct.pack("<H",crc16(raw))

def l8(kind:int,token:int,offset:int,payload:bytes=b"")->bytes:
    if not 1<=token<=0xffffffff or not 0<=offset<=0xffffffff or len(payload)>CHUNK:
        raise ValueError("L8 size")
    raw=struct.pack("<2sBBIIH",b"L8",1,kind,token,offset,len(payload))+payload
    return raw+struct.pack("<H",crc16(raw))

def parse_frame(raw:bytes):
    if raw[:2]==b"L7":
        if len(raw)!=22 or crc16(raw[:-2])!=int.from_bytes(raw[-2:],"little"):
            raise ValueError("L7 CRC")
        return ("L7",raw[3],struct.unpack_from("<I",raw,6)[0],
                0,raw[12:12+raw[5]])
    if raw[:2]!=b"L8" or len(raw)<16 or raw[2]!=1:
        raise ValueError("L8 header")
    kind,token,offset,n=struct.unpack_from("<BIIH",raw,3)
    if len(raw)!=16+n or n>CHUNK or crc16(raw[:-2])!=int.from_bytes(raw[-2:],"little"):
        raise ValueError("L8 CRC")
    return ("L8",kind,token,offset,raw[14:-2])

def validate_image(image:bytes)->dict:
    """Validate Boot8 APP2 layout without pinning the image to an old build.

    SHA256 and CRC32 describe the ACTUAL selected image, never hard-coded
    release constants. UID expectations are separate hardware identities.
    """
    if not isinstance(image,bytes) or not 0x210<len(image)<=APP_MAX:
        raise ValueError("APP2 length outside F303 Application slot")
    sp,pc=struct.unpack_from("<II",image)
    if not ((sp&7)==0 and 0x20000000<=sp<=0x20008000):
        raise ValueError("Invalid F303 stack vector")
    if not (pc&1 and APP_BASE+0x210<=(pc&~1)<APP_BASE+len(image)):
        raise ValueError("Relocated APP2 reset vector invalid")
    if struct.unpack_from("<IIII",image,0x200)!=(0x41505032,APP_BASE,APP_MAX,2):
        raise ValueError("APP2 descriptor invalid")
    return {"size":len(image),"crc32":f"{zlib.crc32(image)&0xFFFFFFFF:08X}",
            "sha256":hashlib.sha256(image).hexdigest()}

def validate_targets(targets):
    if not isinstance(targets, (list, tuple)) or not 1 <= len(targets) <= 10:
        raise ValueError("F407 target count must be 1..10")
    nodes, uids = set(), set()
    for target in targets:
        if not isinstance(target, (list, tuple)) or len(target) != 2:
            raise ValueError("Invalid F407 target entry")
        node, uid = target
        if (type(node) is not int or not 1 <= node <= 127 or node in nodes or
                type(uid) is not int or not 1 <= uid <= 0xffffffff or uid in uids):
            raise ValueError("Invalid or duplicate F407 node/UID")
        nodes.add(node)
        uids.add(uid)
    return tuple(map(tuple, targets))


def decode_targets(payload):
    if len(payload) < 2 or payload[0] != 0 or len(payload) != 2 + 5 * payload[1]:
        raise RuntimeError("Invalid F407 OTA discovery response")
    return validate_targets(tuple(struct.iter_unpack("<BI", payload[2:])))


def discover_targets(bus):
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        payload = bus.ask("L8", 5, timeout=3)[4]
        if payload != bytes((3, 0)):
            return decode_targets(payload)
        time.sleep(.1)
    raise TimeoutError("F407 OTA laser discovery timeout")

class Stream:
    def __init__(self,port:Path,token:int):
        self.token=token
        self.fd=os.open(str(port),os.O_RDWR|os.O_NOCTTY|os.O_NONBLOCK)
        self.old=termios.tcgetattr(self.fd)
        tty.setraw(self.fd,termios.TCSANOW)
        # Prevent a second process from attaching to this PTY mid-Flash.
        fcntl.ioctl(self.fd,termios.TIOCEXCL)
        self.rx=bytearray()
        self.last_ping=time.monotonic()
    def close(self):
        try:
            try:
                fcntl.ioctl(self.fd,termios.TIOCNXCL)
            finally:
                termios.tcsetattr(self.fd,termios.TCSANOW,self.old)
        finally:
            os.close(self.fd)
    def send(self,payload:bytes,timeout:float=3.0):
        remaining=memoryview(payload);deadline=time.monotonic()+timeout
        while remaining:
            left=deadline-time.monotonic()
            if left<=0:raise TimeoutError("PTY write timeout")
            _,w,_=select.select([],[self.fd],[],min(.25,left))
            if w:
                n=os.write(self.fd,remaining)
                if n<=0:raise OSError("PTY disconnected")
                remaining=remaining[n:]
    def recv(self,timeout:float):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            if len(self.rx)>=2:
                pos=self.rx.find(b"L")
                if pos>0:del self.rx[:pos]
                elif pos<0:self.rx.clear()
            if len(self.rx)>=2:
                name=bytes(self.rx[:2])
                if name not in (b"L7",b"L8"):
                    del self.rx[0];continue
                if name==b"L7":size=22
                elif len(self.rx)>=14:
                    n=struct.unpack_from("<H",self.rx,12)[0]
                    if n>CHUNK:del self.rx[0];continue
                    size=16+n
                else:size=0
                if size and len(self.rx)>=size:
                    raw=bytes(self.rx[:size]);del self.rx[:size]
                    return parse_frame(raw)
            readable,_,_=select.select([self.fd],[],[],min(.25,deadline-time.monotonic()))
            if readable:
                fragment=os.read(self.fd,4096)
                if not fragment:raise OSError("PTY EOF")
                self.rx.extend(fragment)
                if len(self.rx)>8192:raise OSError("PTY RX overflow")
        raise TimeoutError("CH7 response timeout")
    def ask(self,name:str,kind:int,offset:int=0,data:bytes=b"",timeout:float=3.0):
        wire=l7(kind,self.token,data) if name=="L7" else l8(kind,self.token,offset,data)
        self.send(wire)
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            frame=self.recv(max(.001,deadline-time.monotonic()))
            expected=(0x83 if name=="L8" and kind==3 else 0x80)
            if (frame[0]==name and frame[1]==expected and
                frame[2]==self.token and frame[3]==offset):
                return frame
        raise TimeoutError(f"{name} cmd={kind} no ACK")
    def ping_if_due(self):
        if time.monotonic()-self.last_ping>=5:
            frame=self.ask("L7",4,timeout=3)
            if frame[1]!=0x80 or frame[4][:1]!=b"\x00":
                raise RuntimeError("CH7 lease ping refused")
            self.last_ping=time.monotonic()

def decode_status(frame):
    _protocol,kind,token,offset,data=frame
    if kind not in (0x80,0x83) or len(data)<16:
        raise RuntimeError("Invalid laser OTA response")
    status=dict(code=data[0],phase=data[1],credits=data[2],error=data[3],
       stream_received=struct.unpack_from("<I",data,4)[0],
       minimum_written=struct.unpack_from("<I",data,8)[0],
       done=struct.unpack_from("<H",data,12)[0],
       failed=struct.unpack_from("<H",data,14)[0])
    if len(data)>=66:
        status["node_bytes"]=list(struct.unpack_from("<10I",data,16))
        status["node_stage"]=list(data[56:66])
    if len(data)>=92:
        status["node_error"]=list(data[66:76])
        (status["can_mailbox_busy"],status["sdo_segments_sent"],
         status["sdo_segments_ack"],status["cursor_reconciled"])=struct.unpack_from("<4I",data,76)
    return status

def confirm_main_capability(bus):
    frame = bus.ask("L7", 4, 0, b"?", timeout=3)
    if not (frame[0] == "L7" and frame[1] == 0x80
            and frame[4] == b"\0B3O1\2\x40\x08"):
        raise RuntimeError("STM32 Main firmware with CH7 target discovery is required; no BEGIN sent")


def close_local_session(bus):
    frame = bus.ask("L7", 3, timeout=3)
    if not (frame[0] == "L7" and frame[1] == 0x80 and frame[4][:1] == b"\0"):
        raise RuntimeError("CH7 CLOSE not confirmed; preserve incomplete journal")


def recovery_targets(record, image_hash):
    if not isinstance(record, dict) or record.get("image") != image_hash:
        raise RuntimeError("Recovery requires the original firmware image")
    targets = validate_targets(record.get("targets"))
    if record.get("nodes") != [node for node, _uid in targets]:
        raise RuntimeError("Recovery journal has inconsistent target identities")
    return targets

def preflight_vehicle(image_hash, targets, *, session):
    session.assert_owned('laser')
    if INCOMPLETE.exists():
        record = json.loads(INCOMPLETE.read_text())
        if targets is None or targets != recovery_targets(record, image_hash):
            raise RuntimeError('Incomplete OTA requires the original image and target set')
    gateway = json.loads(Path('/run/b300/gateway-status.json').read_text())
    if gateway.get('channels', {}).get('laser_ota', {}).get('client_connected'):
        raise RuntimeError('CH7 already connected')
    from tools.laser_ota.session import otad_status, validate_main
    return validate_main(otad_status())


def sync_directory(path: Path):
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable_json(path:Path,record:dict):
    temp=path.with_suffix(".new")
    with temp.open("w") as file:
        json.dump(record,file,indent=2);file.flush();os.fsync(file.fileno())
    temp.replace(path)
    sync_directory(path.parent)

def progress_snapshot(path:Path|None, data:dict):
    if path is not None:
        durable_json(path, dict(data, updated_at=time.time()))

def flash(args,image:bytes,targets, *, session):
    import secrets
    verified_image = validate_image(image)
    image_hash = verified_image["sha256"]
    preflight = lambda: preflight_vehicle(image_hash, targets, session=session)
    preflight()
    args.report.parent.mkdir(parents=True,exist_ok=True)
    LOCK.parent.mkdir(parents=True,exist_ok=True)
    with LOCK.open("a+") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        preflight()
        report={"variant":"main-canopen",
                "image":image_hash,"image_bytes":verified_image["size"],
                "crc32":verified_image["crc32"],"started":time.time(),"phase":"RECOVERY_REQUIRED"}
        progress_snapshot(args.progress_file, {
            "phase":"OPEN","image_bytes":len(image),
            "stream_received":0,"minimum_written":0,"done":0,"failed":0})
        token=secrets.randbelow(0xffffffff)+1
        bus=Stream(args.port,token)
        close_attempted = False
        try:
            open_reply=bus.ask("L7",1,0,b"L")
            if open_reply[1]!=0x80 or open_reply[4][:1]!=b"\0":
                raise RuntimeError("F407 local lease rejected before BEGIN: " + repr(open_reply))
            confirm_main_capability(bus)
            request_manifest = struct.pack("<II", len(image), int(verified_image["crc32"], 16))
            op = 1
            if targets is None:
                progress_snapshot(args.progress_file, {"phase": "DISCOVER", "image_bytes": len(image)})
                targets = discover_targets(bus)
            else:
                op = 6
                request_manifest += bytes((len(targets),))
                request_manifest += b"".join(struct.pack("<BI", *target) for target in targets)
            chosen = [node for node, _uid in targets]
            mask = (1 << len(chosen)) - 1
            report.update(nodes=chosen, targets=targets, target_mask=mask)
            session.activate(nodes=chosen, targets=targets)
            print("OTA_LASER_FROZEN_TARGETS", json.dumps(chosen), flush=True)
            # Opening/refusing a transport lease cannot modify laser Flash.
            # Persist before BEGIN so all potentially modifying outcomes remain guarded.
            durable_json(INCOMPLETE, report)
            begin=decode_status(bus.ask("L8",op,0,request_manifest))
            if begin["code"]!=0 or begin["phase"]!=1:
                raise RuntimeError("L8 BEGIN refused: "+str(begin))
            offset=0;last_report=0.
            preflight_observed=False
            stream_status = {}
            def wait_local_preflight():
                # HIL staging barrier: stop uploading at 3584B until all
                # selected F303 nodes reach S_SEG (=20). Logs every state
                # transition so a timeout cannot destroy its diagnosis.
                deadline=time.monotonic()+15.0
                previous=None
                indices=range(len(chosen))
                while time.monotonic()<deadline:
                    bus.ping_if_due()
                    snap=decode_status(bus.ask("L8",3,timeout=3))
                    states=tuple(snap.get("node_stage",[0]*10)[i] for i in indices)
                    key=(snap["phase"],snap["failed"],states,
                         tuple(snap.get("node_error",[0]*10)[i] for i in indices))
                    if key!=previous:
                        print("PREFLIGHT_STAGE",json.dumps(snap),flush=True)
                        progress_snapshot(args.progress_file, dict(
                            snap, stage="PREFLIGHT", nodes=chosen, target_mask=mask))
                        previous=key
                    if snap["phase"] in (5,6) or snap["failed"]:
                        raise RuntimeError("F407 preflight failed: "+str(snap))
                    if snap["phase"]==3 and all(stage==20 for stage in states):
                        print("PREFLIGHT_READY_TO_STREAM",states,flush=True)
                        return
                    time.sleep(.08)
                raise RuntimeError("Preflight did not reach S_SEG within 15 seconds: "+str(previous))
            while offset<len(image):
                bus.ping_if_due()
                piece=image[offset:offset+CHUNK]
                try:
                    answer=decode_status(bus.ask("L8",2,offset,piece,timeout=3))
                except TimeoutError:
                    # Never guess after missing CH7 ACK; read authoritative F407 cursor.
                    answer=decode_status(bus.ask("L8",3))
                    if answer["stream_received"]==offset+len(piece):offset+=len(piece);continue
                    if answer["stream_received"]!=offset:raise RuntimeError("Laser OTA stream cursor diverged")
                    continue
                if answer["code"]==3:  # No free double buffer: bounded backpressure.
                    time.sleep(.035);continue
                if answer["code"]!=0 or answer["stream_received"]!=offset+len(piece):
                    try:
                        extra=decode_status(bus.ask("L8",3,timeout=3))
                        print("FLASH_FAILURE_SNAPSHOT",json.dumps(extra),flush=True)
                    except Exception as e:
                        print("FLASH_FAILURE_SNAPSHOT_UNAVAILABLE",repr(e),flush=True)
                    raise RuntimeError("Stream segment rejected: "+str(answer))
                offset+=len(piece)
                if offset==BLOCK and not preflight_observed:
                    wait_local_preflight()
                    preflight_observed=True
                if time.monotonic()-last_report>2:
                    try:
                        stream_status = decode_status(bus.ask("L8", 3, timeout=.3))
                    except (TimeoutError, ValueError, RuntimeError):
                        # Progress polling must not decide whether firmware transfer can continue.
                        pass
                    progress_snapshot(args.progress_file, dict(
                        stream_status, phase="STREAM", nodes=chosen, target_mask=mask,
                        image_bytes=len(image), stream_received=offset,
                        percent=round(100 * stream_status.get("minimum_written", 0) / len(image), 2)))
                    print(f"staged {offset}/{len(image)}",flush=True);last_report=time.monotonic()
            deadline=time.monotonic()+2400
            while time.monotonic()<deadline:
                bus.ping_if_due()
                status=decode_status(bus.ask("L8",3,timeout=3))
                if status["phase"] in (5,6) or status["failed"]:
                    raise RuntimeError("F407 aborted local SDO: "+str(status))
                if status["phase"]==4 and status["done"]==mask:
                    report["phase"]="ALL_NODES_VERIFIED"
                    report["completed"]=time.time()
                    report["final_status"]=status
                    close_attempted = True
                    close_local_session(bus)
                    durable_json(args.report,report)
                    progress_snapshot(args.progress_file, dict(status, phase=report['phase'], percent=100,
                                      verified_nodes=chosen))
                    INCOMPLETE.unlink(missing_ok=True)
                    sync_directory(INCOMPLETE.parent)
                    print(json.dumps({"PASS":True,"verified_nodes":chosen,                                      "status":status,"seconds":time.time()-report["started"]}),flush=True)
                    return mask
                if time.monotonic()-last_report>2:
                    progress_snapshot(args.progress_file, dict(status, phase="SDO_TRANSFER",
                        image_bytes=len(image), nodes=chosen, target_mask=mask, percent=round(
                        100*status.get("minimum_written",0)/len(image),2)))
                    print("Progress:",status,flush=True);last_report=time.monotonic()
                time.sleep(.25)
            raise TimeoutError("F407 local SDO timeout; preserve marker")
        finally:
            try:
                # Client close does NOT clear an incomplete marker.
                if not close_attempted:
                    close_attempted = True
                    close_local_session(bus)
            except Exception:pass
            bus.close()

def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from tools.laser_ota.session import run_main_session
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', type=Path, required=True)
    parser.add_argument('--firmware-name', help=argparse.SUPPRESS)
    parser.add_argument('--port', type=Path, default=PTY)
    parser.add_argument('--report', type=Path, default=ROOT/'laser-canopen-ota/latest-report.json')
    parser.add_argument('--progress-file', type=Path, default=ROOT/'laser-canopen-ota/latest-progress.json')
    parser.add_argument('--recover-incomplete', action='store_true', help='Recover original targets with the same image')
    parser.add_argument('--flash', action='store_true', help='Flash all online managed lasers using an exclusive Pi session')
    args=parser.parse_args()
    image=args.image.read_bytes()
    print(json.dumps(validate_image(image), indent=2), flush=True)
    if not args.flash:
        print('IMAGE_VALIDATED; no UART/CAN access. Add --flash to discover and update all online lasers.')
        return
    try:
        run_main_session(args, image)
    except BaseException as error:
        progress_snapshot(args.progress_file, {'phase':'FAILED','error':str(error),
            'recovery_required':INCOMPLETE.exists() or (ROOT/'.ota-session.json').exists()})
        raise


if __name__=='__main__':
    main()
