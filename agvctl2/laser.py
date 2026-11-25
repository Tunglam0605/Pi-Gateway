"""Commands use STM32's existing single CANopen owner."""
import struct
import threading

STATES = ("idle", "queued", "running", "applied_verified", "tx_accepted", "failed", "superseded")


def encode_command(command, target_kind, target, operation_id, *, seconds=5, config=None):
    if command not in ("locate", "cancel", "configure") or target_kind not in ("node", "group"):
        raise ValueError("Invalid laser command or target kind")
    if not 1 <= operation_id <= 0xFFFFFFFF:
        raise ValueError("Operation ID must be nonzero u32")
    if command == "cancel":
        if target_kind != "node" or target != 0:
            raise ValueError("Cancel uses node target 0")
        seconds = 0
    elif target_kind == "node":
        if not 1 <= target <= 127:
            raise ValueError("Node ID must be in 1..127")
    elif command != "configure" or not 0 <= target <= 5:
        raise ValueError("Only Configure accepts a legacy group, in 0..5")
    if command == "locate" and not 1 <= seconds <= 60:
        raise ValueError("Locate duration must be in 1..60 seconds")
    if command == "configure":
        seconds = 0
    raw = struct.pack("<HBBBBI", 1, {"locate": 1, "cancel": 2, "configure": 3}[command],
                      int(target_kind == "group"), target, seconds, operation_id)
    if command == "configure":
        if config is None or len(config) != 7 or any(type(v) is not int for v in config):
            raise ValueError("Configure requires enabled,row_first,row_last,col_first,col_last,stop_mm,slow_mm")
        enabled, r0, r1, c0, c1, stop, slow = config
        if (enabled not in (0, 1) or not 0 <= r0 <= r1 <= 7 or not 0 <= c0 <= c1 <= 7
                or (r1-r0+1)*(c1-c0+1) < 3 or not 0 < stop <= slow <= 2000):
            raise ValueError("Invalid laser configuration")
        raw += struct.pack("<BBBBBHH", *config)
    return raw


def decode_result(payload):
    if len(payload) != 22:
        raise ValueError("Laser result must contain exactly 22 bytes")
    version, submit, state, ident, abort, requested, completed, failed, command, kind, target = struct.unpack_from(
        "<HBBIIHHHBBB", payload)
    if version != 1 or state >= len(STATES) or submit not in (0, 1, 2, 3, 255):
        raise ValueError("Unsupported laser result")
    return dict(version=version, submit_result=submit, state=STATES[state],
                operation_id=ident, abort_code=abort, requested_mask=requested,
                completed_mask=completed, failed_mask=failed, command=command,
                target_kind=kind, target=target)


class LaserClient:
    def __init__(self, client):
        self.client = client
        self._lock = threading.Lock()

    def status(self):
        return decode_result(self.client.request(17))

    def submit(self, command, target_kind="node", target=0, **kwargs):
        with self._lock:
            current = self.status()
            ident = current["operation_id"] + 1
            # Validate before sending; ID exhaustion requires a new boot context,
            # never force a reset or replay an older operation.
            wire = encode_command(command, target_kind, target, ident, **kwargs)
            try:
                response = decode_result(self.client.request(17, wire))
            except TimeoutError as exc:
                raise TimeoutError("Laser command outcome unknown; query 'laser status', do not replay automatically") from exc
            except (OSError, ConnectionError, ValueError) as exc:
                raise ConnectionError("Laser command outcome unknown after dispatch; reconnect and query 'laser status', do not replay automatically") from exc
            if response["submit_result"] == 0 and response["operation_id"] != ident:
                raise ValueError("Laser operation context changed; outcome unknown")
            return response
