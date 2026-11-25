"""Version 2 CH8 wheel intent. Acceptance never confirms physical motion."""
import functools
import struct
import threading
import time

REQUEST = struct.Struct("<HBBIIhh")
RESPONSE = struct.Struct("<HBBBBHIIhhI")
RESULTS = ("OK", "INVALID", "NOT_MANUAL", "BUSY", "WRONG_SESSION",
           "WRONG_GENERATION", "SEQUENCE", "DISARMED", "NOT_RUNNING", "UNAVAILABLE")


class MotionRejectedError(RuntimeError):
    """A well-formed MCU refusal; the transport session remains connected."""

    def __init__(self, status):
        self.status = status
        detail = {
            "NOT_RUNNING": "Vehicle is STOP/E-stop; check the original RUN/STOP/E-stop controls, then send a new move",
            "NOT_MANUAL": "STM32 is not Manual; check the original Service mode before a new move",
            "DISARMED": "Drive is disarmed; a new explicit move may acquire at zero",
            "BUSY": "Another drive owner is active; no takeover was performed",
        }.get(status["result"], "No automatic command replay; inspect state before a new command")
        super().__init__("CH8 control rejected: " + status["result"] + ". " + detail)


def _serialized(method):
    @functools.wraps(method)
    def call(self, *args, **kwargs):
        with self._lifecycle_lock:
            return method(self, *args, **kwargs)
    return call


class MotionClient:
    def __init__(self, service, controller):
        self.service = service
        self.controller = controller
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.RLock()
        self._cancel = threading.Event()
        self._thread = None
        self._closed = False
        self._sequence = 0
        self._generation = None
        self._armed = False
        self._pair = (0, 0)
        self.error = None

    def _decode(self, data):
        if len(data) != RESPONSE.size:
            raise ValueError("Unsupported CH8 control firmware (expected v2 response)")
        version, result, state, flags, reserved, timeout, generation, sequence, left, right, age = RESPONSE.unpack(data)
        if version != 2 or reserved or timeout != 300 or state > 5 or result > 9 or flags & ~15:
            raise ValueError("Unsupported or malformed CH8 control response")
        status = dict(source="CH8 Service", version=version, result=RESULTS[result], state=state,
                      flags=flags, timeout_ms=timeout, generation=generation, sequence=sequence,
                      left=left, right=right, age_ms=age)
        if result:
            raise MotionRejectedError(status)
        return status

    def status(self):
        return self._decode(self.service.request(18))

    capability = status

    def _command(self, op, pair=(0, 0), *, guarded=False, renew_until=None):
        if self._sequence == 0xffffffff:
            raise ConnectionError("Motion sequence exhausted; reopen session")
        self._sequence += 1
        payload = REQUEST.pack(2, op, 0, 0 if op == 1 else self._generation,
                               self._sequence, *pair)
        kwargs = dict(cancel=self._cancel, guard=self.controller.is_connected) if guarded else {}
        if op == 2:
            kwargs["coalesce"] = "wheels"
            if renew_until is not None:
                kwargs["guard"] = lambda: (
                    self.controller.is_connected() and time.monotonic() < renew_until()
                )
        reply = self._decode(self.service.request(18, payload, **kwargs))
        if reply['sequence'] != self._sequence or (op != 1 and reply['generation'] != self._generation):
            raise ConnectionError("CH8 control response does not match command")
        return reply

    def _alive(self):
        if not self.controller.is_connected():
            raise ConnectionError("Original Controller session disconnected; motion disarmed")

    def _acquire(self):
        self._alive()
        self.capability()
        response = self._command(1, guarded=True)
        self._generation = response['generation']
        self._armed = True
        return response

    @_serialized
    def acquire(self):
        self._halt_renewal()
        with self._lock:
            self._ensure_open()
            self._cancel = threading.Event()
            try:
                return self._acquire()
            except Exception as exc:
                self._fail(exc)
                raise

    def _ensure_open(self):
        if self._closed:
            raise ConnectionError("Motion client closed")

    def _fail(self, exc):
        self.error = str(exc)
        self._armed = False
        self._cancel.set()

    def _halt_renewal(self):
        self._cancel.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        self._thread = None

    @_serialized
    def set_wheels(self, left, right, *, renew_until=None):
        if any(type(v) is not int or not -255 <= v <= 255 for v in (left, right)):
            raise ValueError("Wheel speeds must be integers in -255..255")
        self._halt_renewal()
        with self._lock:
            self._ensure_open()
            self._cancel = threading.Event()
            try:
                self._alive()
                # A new user intent may arrive long after an idle STOP expired.
                # Observe first; only this explicit call may reacquire at zero.
                # The renewal loop never acquires or replays a rejected drive.
                if self._armed:
                    status = self.status()
                    self._armed = (status['state'] in (1, 2)
                                   and status['generation'] == self._generation
                                   and status['flags'] & 12 == 12)
                if not self._armed:
                    self._acquire()
                if renew_until is not None and time.monotonic() >= renew_until():
                    raise ValueError("Keyboard input expired before drive")
                response = self._command(2, (left, right), guarded=True, renew_until=renew_until)
                self._pair = (left, right)
                self.error = None
            except Exception as exc:
                self._fail(exc)
                raise
            self._thread = threading.Thread(target=self._renew, args=(renew_until,), name="b300-motion", daemon=True)
            self._thread.start()
            return response

    def _renew(self, renew_until=None):
        deadline = time.monotonic() + .1
        while not self._cancel.wait(max(0, deadline - time.monotonic())):
            with self._lock:
                if self._cancel.is_set():
                    return
                try:
                    self._alive()
                    if renew_until is not None and time.monotonic() >= renew_until():
                        self._command(3)
                        return
                    self._command(2, self._pair, guarded=True, renew_until=renew_until)
                except Exception as exc:
                    self._fail(exc)
                    return
            deadline += .1
            if deadline < time.monotonic():
                deadline = time.monotonic() + .1

    @_serialized
    def stop(self):
        self._halt_renewal()
        with self._lock:
            self._ensure_open()
            try:
                if self._generation is None:
                    self._cancel = threading.Event()
                    self._acquire()
                reply = self._command(3)
                self._armed = reply['state'] in (1, 2)
                return reply
            except Exception as exc:
                self._fail(exc)
                raise

    @_serialized
    def release(self):
        self._halt_renewal()
        with self._lock:
            self._ensure_open()
            try:
                if self._generation is not None:
                    return self._command(4)
            finally:
                self._armed = False

    @_serialized
    def close(self):
        if self._closed:
            return
        self._halt_renewal()
        try:
            if self._generation is not None:
                try:
                    self.stop()
                finally:
                    self.release()
        finally:
            self._closed = True
