"""Service shell. All vehicle connections are explicit and owned by main()."""
import argparse
import json
import shlex
import sys

from .controller_client import ControllerClient, encode_command
from .service_client import ServiceClient, DiagnosticsMonitor
from .laser import LaserClient
from .keyboard_control import KeyboardControl
from .motion import MotionClient, MotionRejectedError
from .service_scheduler import ServiceScheduler
from .line_editing import configure_line_editing
from .diagnostics_view import format_diagnostics, watch_diagnostics

HELP = """move F|B|L|R <speed 0..255> CH8 Manual wheel intent; renews at target 10 Hz
move S                    CH8 stop (original TCP remains mode owner)
lift up|down|stop|status   Original lift commands
lamp left|right|both|head|tail [color 1..7]  Test lamps for 5 seconds
lamp off                  Cancel lamp test
param app version         Original application version
diag start                Poll Diagnostics at fixed 10 Hz
diag status               Show latest snapshot as parameter tables
diag watch [overview|laser|health]   Live dashboard; l: lasers, h: health, o: overview
                          Starts 10 Hz polling if Diagnostics is not running
diag watch laser          Show all ten laser nodes directly
diag watch control <1..255>  Live diagnostics and keyboard controls
                          Tap W/S: forward/reverse; Q/E: steer; A/D: spin in place
                          Space: stop; left/right arrows: turn signals; up/down: lift
diag stop                 Stop Diagnostics polling
laser status              Query cached operation result
laser locate <node> [seconds 1..60]
laser cancel
laser configure node|group <id> <enabled> <row0> <row1> <col0> <col1> <stop_mm> <slow_mm>
                          Group IDs are 0..5; configuration is one-shot
help                      Show commands
exit                      Close this session using original mode behavior

Tab                       Complete a keyword or display matching commands
Up/Down                   Recall commands from this session

CH8 acceptance confirms command receipt, not physical movement.
Motion requires v2 firmware and a live original Controller connection.
Service mode does not force RUNNING; use the original vehicle RUN controls.
Laser tx_accepted requires visual confirmation; applied_verified is readback.
Snapshot observation time does not prove sensor freshness; null means unavailable.
"""


class Shell:
    def __init__(self, controller, service):
        self.controller = controller
        self.service = ServiceScheduler(service)
        self.monitor = DiagnosticsMonitor(self.service)
        self.laser = LaserClient(self.service)
        self.motion = MotionClient(self.service, controller)

    def execute(self, line):
        t = shlex.split(line)
        if not t:
            return ""
        if t == ["help"]:
            return HELP
        if t[0] == "move":
            if t == ["move", "S"]:
                return json.dumps(self.motion.stop())
            if (len(t) != 3 or t[1] not in ("F", "B", "L", "R")
                    or not t[2].isascii() or not t[2].isdecimal() or not 0 <= int(t[2]) <= 255):
                raise ValueError("Use move F|B|L|R <speed 0..255> or move S")
            v = int(t[2])
            pair = {"F": (v, v), "B": (-v, -v), "L": (-v, v), "R": (v, -v)}[t[1]]
            return json.dumps(self.motion.set_wheels(*pair))
        if t[0] in ("lift", "param"):
            encode_command(t)
            return self.controller.command(t).rstrip()
        if t[0] == "lamp":
            modes = {"off": 0, "left": 1, "right": 2, "both": 3, "head": 4, "tail": 8}
            if (len(t) not in (2, 3) or t[1] not in modes
                    or (len(t) == 3 and (t[1] == "off" or t[2] not in tuple("1234567")))):
                raise ValueError("Use lamp left|right|both|head|tail [color 1..7] or lamp off")
            self.set_lamps(modes[t[1]], int(t[2]) if len(t) == 3 else 1)
            return "Lamp test cancelled" if t[1] == "off" else f"Testing {t[1]} for 5 seconds"
        if t[0] == "diag":
            if t[1:] == ["help"]:
                return HELP
            if t[1:] == ["start"]:
                self.monitor.start()
                return "Diagnostics 10 Hz started; use diag status or diag watch"
            if t[1:] == ["stop"]:
                self.monitor.stop()
                return "Diagnostics polling stopped"
            if t[1:] == ["status"]:
                return format_diagnostics(self.monitor.status())
            if t[1:3] == ["watch", "control"]:
                if (len(t) != 4 or not t[3].isascii() or not t[3].isdecimal()
                        or not 1 <= int(t[3]) <= 255):
                    raise ValueError("Use diag watch control <speed 1..255>")
                return self.watch_control(int(t[3]))
            if len(t) in (2, 3) and t[1] == "watch":
                view = t[2] if len(t) == 3 else "overview"
                if view not in ("overview", "laser", "health"):
                    raise ValueError("Use diag watch [overview|laser|health]")
                if not self.monitor.status()["running"]:
                    self.monitor.start()
                try:
                    watch_diagnostics(self.monitor, initial_view=view)
                except KeyboardInterrupt:
                    pass
                finally:
                    self.monitor.stop()
                return "Diagnostics display and polling stopped"
            raise ValueError("Use diag start, status, watch, stop or help")
        if t[0] == "laser":
            if t[1:] == ["help"]:
                return HELP
            if t[1:] == ["status"]:
                result = self.laser.status()
            elif t[1:] == ["cancel"]:
                result = self.laser.submit("cancel")
            elif len(t) in (3, 4) and t[1] == "locate":
                result = self.laser.submit("locate", "node", int(t[2]),
                                           seconds=int(t[3]) if len(t) == 4 else 5)
            elif len(t) == 11 and t[1] == "configure":
                result = self.laser.submit("configure", t[2], int(t[3]),
                                           config=[int(v) for v in t[4:]])
            else:
                raise ValueError("Use laser help")
            return json.dumps(result, indent=2)
        raise ValueError("Unknown command; use help")


    def set_lamps(self, mask, color):
        try:
            reply = self.service.request(19, bytes((mask, color)), guard=self.controller.is_connected)
        except TimeoutError as error:
            raise ValueError("No lamp response from Main; check firmware support and Service connection") from error
        if reply == b"\x02":
            raise ValueError("Lamp test is unavailable in the current vehicle state")
        if reply != b"\x00":
            raise ValueError("Main rejected the lamp command or sent an invalid reply")

    def watch_control(self, speed):
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise ValueError("Keyboard control needs an interactive terminal")
        # Clear any latched move left by a prior CLI command.
        self.motion.stop()
        control = KeyboardControl(self, speed)
        try:
            if not self.monitor.status()["running"]:
                self.monitor.start()
            watch_diagnostics(self.monitor, controls=control)
        finally:
            try:
                control.close()
            finally:
                self.monitor.stop()
        return "Keyboard control ended"

    def close(self):
        try:
            self.motion.close()
        finally:
            try:
                self.monitor.stop()
            finally:
                self.service.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="B300 independent Service CLI; connecting requests Service mode")
    parser.add_argument("--host", default="127.0.0.1", help="Controller TCP host")
    parser.add_argument("--port", type=int, default=5523)
    parser.add_argument("--service", default="/run/b300/tty-service")
    args = parser.parse_args(argv)
    configure_line_editing()
    # Open the new endpoint before the mode-changing TCP session, so a missing
    # tty-service cannot leave an unintended short-lived Service connection.
    try:
        service = ServiceClient(args.service)
    except BlockingIOError:
        print("CH8 is in use. Exit the other agvctl2 session. If it is suspended, use fg in its terminal first.",
              file=sys.stderr)
        return 1
    controller = None
    shell = None
    try:
        controller = ControllerClient(args.host, args.port)
        shell = Shell(controller, service)
        print("agvctl2: Controller session connected, Service requested. Type help.")
        while True:
            try:
                line = input("agvctl2> ")
                if line.strip() == "exit":
                    break
                print(shell.execute(line))
            except (EOFError, KeyboardInterrupt):
                break
            except MotionRejectedError as exc:
                # A valid MCU refusal is not a disconnected Controller session.
                # Keep Manual available, with renewal cancelled and no replay.
                print(f"Command rejected: {exc}")
            except ConnectionError as exc:
                print(f"Session closed: {exc}")
                break
            except (ValueError, OSError, TimeoutError) as exc:
                print(f"Error: {exc}")
                if controller.sock is None:
                    break
    finally:
        try:
            if shell is not None:
                shell.close()
        finally:
            if controller is not None:
                controller.close()
            service.close()
    return 0
