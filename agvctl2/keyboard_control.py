"""Keyboard intent for the interactive Service dashboard."""
import time

from .motion import MotionRejectedError

DRIVE_KEYS = {"w": (1, 0), "s": (-1, 0), "a": (0, -1), "d": (0, 1)}
STEER_KEYS = {"q": -1, "e": 1}
LAMP_KEYS = {"left": 1, "right": 2, "f": 4, "r": 8}
STOPPED = (0, 0)
DASHBOARD_TIMEOUT = .5
REPEAT_GAP = .65
CONTROL_ERRORS = (MotionRejectedError, ValueError, OSError)
COLORS = {1: "red", 2: "green", 3: "yellow", 4: "blue",
          5: "magenta", 6: "cyan", 7: "white"}


def wheel_pair(forward, steer, speed):
    left, right = forward + steer, forward - steer
    scale = max(1, abs(left), abs(right))
    return int(left * speed / scale), int(right * speed / scale)


class KeyboardControl:
    def __init__(self, shell, speed):
        self.shell = shell
        self.speed = speed
        self.intent = STOPPED
        self.pair = STOPPED
        self.drive_unconfirmed = False
        self.dashboard_deadline = time.monotonic() + DASHBOARD_TIMEOUT
        self.inhibit_until = 0.0
        self.last_press = {}
        self.lamps = 0
        self.color = 1
        self.lamp_due = None
        self.lift_used = False
        self.message = ""

    def footer(self):
        return [
            "Space: STOP | W/S: drive | Q/E: steer | A/D: spin | Esc: exit",
            f"↑/↓: lift | ←/→: signals | F/R: lamps | 1–7: {COLORS[self.color]} | N/P: page",
            f"Tap to latch | Speed {self.speed} | Wheels {self.pair[0]:+d}/{self.pair[1]:+d} | {self.message}",
        ]

    def _stop_wheels(self):
        self.intent = STOPPED
        if self.drive_unconfirmed or self.pair != STOPPED:
            self.drive_unconfirmed = True
            self.shell.motion.stop()
            self.drive_unconfirmed = False
            self.pair = STOPPED

    def _stop_controls(self):
        self.inhibit_until = time.monotonic() + REPEAT_GAP
        try:
            self._stop_wheels()
        finally:
            if self.lift_used and self.shell.controller.is_connected():
                self.message = self.shell.execute("lift stop")
                self.lift_used = False

    def _lamps(self):
        self.shell.set_lamps(self.lamps or 16, self.color)
        self.lamp_due = time.monotonic() + 2

    def discard_stale_input(self):
        if time.monotonic() < self.dashboard_deadline:
            return False
        self._stop_controls()
        self.dashboard_deadline = time.monotonic() + DASHBOARD_TIMEOUT
        self.message = "Dashboard stalled; queued keys discarded"
        return True

    def _renew_until(self):
        return self.dashboard_deadline

    def tick(self):
        if self.discard_stale_input():
            return
        now = time.monotonic()
        self.dashboard_deadline = now + DASHBOARD_TIMEOUT
        pair = wheel_pair(*self.intent, self.speed)
        try:
            motion_error = self.shell.motion.error if self.pair != STOPPED else None
            if pair != STOPPED and (self.drive_unconfirmed or motion_error):
                raise ConnectionError(motion_error or "Previous STOP not confirmed")
            if pair != STOPPED and pair != self.pair:
                self.drive_unconfirmed = True
                self.shell.motion.set_wheels(*pair, renew_until=self._renew_until)
                self.pair = pair
                self.drive_unconfirmed = False
        except CONTROL_ERRORS as error:
            self.message = str(error)
            try:
                self._stop_controls()
            except CONTROL_ERRORS as stop_error:
                self.message = f"{error}; STOP not confirmed: {stop_error}"
            return
        if self.lamp_due is not None and now >= self.lamp_due:
            try:
                self._lamps()
            except (ValueError, OSError) as error:
                self.message = str(error)
                self.lamp_due = None

    def key(self, ch):
        now = time.monotonic()
        if ch in DRIVE_KEYS or ch in STEER_KEYS:
            if now < self.inhibit_until:
                # SSH sends key repeats but no release. Require a quiet gap after STOP.
                self.inhibit_until = now + REPEAT_GAP
            elif ch in DRIVE_KEYS:
                self.intent = DRIVE_KEYS[ch]
            elif self.intent[0]:
                self.intent = (self.intent[0], STEER_KEYS[ch])
            return True
        if ch not in (" ", "up", "down", *LAMP_KEYS, *map(str, COLORS)):
            return False
        if ch == " ":
            self._stop_controls()
            return True
        previous = self.last_press.get(ch, float("-inf"))
        self.last_press[ch] = now
        if now - previous < REPEAT_GAP:
            return True
        try:
            if ch in ("up", "down"):
                self.lift_used = True
                self.message = self.shell.execute("lift " + ch)
            else:
                if ch in LAMP_KEYS:
                    self.lamps ^= LAMP_KEYS[ch]
                else:
                    self.color = int(ch)
                    if self.lamp_due is None:
                        return True
                self._lamps()
                self.message = f"Lamps set to {COLORS[self.color]}"
        except (ValueError, OSError) as error:
            self.message = str(error)
            self.lamp_due = None
        return True

    def close(self):
        try:
            self._stop_controls()
        finally:
            if self.lamp_due is not None:
                self.shell.set_lamps(0, self.color)
