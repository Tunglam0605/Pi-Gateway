"""Decode explicit LE Diagnostics v1; unavailable fields remain unavailable."""
import math
import struct


def _tick(value):
    return None if value == 0xFFFFFFFF else value


def _float(value):
    return value if math.isfinite(value) else None


def decode_diagnostics(payload):
    if len(payload) != 432:
        raise ValueError("Diagnostics response must contain exactly 432 bytes")
    version, length, seq, tick, valid = struct.unpack_from("<HHIII", payload)
    count = payload[16]
    if version != 1 or length != 432 or count > 10:
        raise ValueError("Unsupported Diagnostics version, length or laser count")
    result = dict(version=version, sequence=seq, stm_tick=tick, available=valid)
    e = struct.unpack_from("<iiqqffII", payload, 20)
    result["encoder"] = dict(zip(("left_delta", "right_delta", "left_total", "right_total",
        "left_mps", "right_mps", "sample_tick", "sample_sequence"),
        (*e[:4], _float(e[4]), _float(e[5]), _tick(e[6]), e[7]))) if valid & 1 else None
    imu = struct.unpack_from("<fffIIIBBB", payload, 60)
    result["imu"] = dict(angle_deg=[_float(v) for v in imu[:3]], sequence=imu[3],
        sample_tick=_tick(imu[4]), observed_tick=imu[5], comm_error=imu[6],
        sensor_error=imu[7], has_sample=bool(imu[8])) if valid & 2 else None
    qr = struct.unpack_from("<fffIIIIIIIBBBBBB", payload, 88)
    result["qr"] = dict(x_mm=_float(qr[0]), y_mm=_float(qr[1]), angle_deg=_float(qr[2]),
        code=qr[3], last_route_code=qr[4], frame_sequence=qr[5], sample_sequence=qr[6],
        frame_tick=_tick(qr[7]), last_detect_tick=_tick(qr[8]), observed_tick=qr[9],
        detect=bool(qr[10]), repair=bool(qr[11]), comm_error=qr[12], reader_error=qr[13],
        has_frame=bool(qr[14]), has_detection=bool(qr[15])) if valid & 4 else None
    values = struct.unpack_from("<IHHHBBBBBBI", payload, 136)
    result["inputs"] = dict(observed_tick=values[0],
        buttons={name: bool(values[1] & (1 << bit)) if values[2] & (1 << bit) else None
                 for bit, name in enumerate(("run", "stop", "estop", "lift_up", "lift_down"))},
        remote_bits=values[3] if values[9] & 1 else None, mode=values[4],
        status=values[5], lift_sensors_raw=values[6], sd_status=values[7],
        overcurrent=values[8], combined_estop=bool(values[9] & 2),
        remote_sample_tick=_tick(values[10])) if valid & 8 else None
    sd = struct.unpack_from("<IIIBBBBB", payload, 156)
    result["sd"] = dict(observed_tick=sd[0], valid_fields=sd[7],
        status=sd[3] if sd[7] & 1 else None,
        mount_result=sd[4] if sd[7] & 2 else None,
        param_result=sd[5] if sd[7] & 4 else None,
        route_result=sd[6] if sd[7] & 8 else None,
        bytes_read=sd[1] if sd[7] & 16 else None,
        bytes_written=sd[2] if sd[7] & 32 else None) if valid & 16 else None
    music = struct.unpack_from("<IIBBBBBB", payload, 176)
    result["music"] = dict(observed_tick=music[0], valid_fields=music[7],
        state=music[2] if music[7] & 1 else None,
        track=music[3] if music[7] & 1 else None,
        volume=music[4] if music[7] & 1 else None) if valid & 32 else None
    result["laser"] = None
    if valid & 64:
        result["laser"] = []
        for index in range(count):
            n = struct.unpack_from("<BBBBBBBBHHIII", payload, 192 + index * 24)
            result["laser"].append(dict(node_id=n[0], legacy_slot=n[1], group=n[2],
                requested_enable=bool(n[3] & 1), online=bool(n[3] & 2),
                configured=bool(n[3] & 4), contract_verified=bool(n[3] & 8),
                config_error=bool(n[3] & 16), has_sample=bool(n[3] & 32),
                emcy_active=bool(n[3] & 64), has_heartbeat=bool(n[3] & 128),
                nmt_state=n[4], warning=n[5], quality=n[6], emcy_register=n[7],
                minimum_distance_mm=n[8], emcy_code=n[9], applied_version=n[10],
                heartbeat_age_ms=_tick(n[11]), tpdo_age_ms=_tick(n[12])))
    return result
