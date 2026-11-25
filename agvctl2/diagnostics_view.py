"""Fixed terminal tables for the existing Diagnostics cache; no hardware I/O."""
import math
import os
import select
import sys
import termios
import textwrap
from itertools import zip_longest

from .terminal_style import is_border, palette, state_segments


MODE = {0: "AUTO", 1: "MANUAL"}
VEHICLE = {0: "RUNNING", 1: "STOP", 2: "E-STOP"}
SD_STATE = {0: "UNKNOWN", 1: "READY", 2: "ERROR", 3: "READING", 4: "WRITING"}
SUCCESS = {0: "ERROR", 1: "OK"}
NMT = {0: "BOOTUP", 4: "STOPPED", 5: "OPERATIONAL", 127: "PRE-OP"}
WARNING = {0: "CLEAR", 1: "SLOW", 2: "STOP", 3: "OPTICAL", 255: "UNKNOWN"}
QUALITY = (
    (0x01, "VALID"), (0x02, "STALE"), (0x04, "SENSOR_FAULT"),
    (0x08, "UNCONFIGURED"), (0x10, "WAIT_FRAME"), (0x20, "DISABLED"),
    (0x40, "PARTIAL"),
)


def _enum(value, names):
    return "--" if value is None else f"{names.get(value, 'UNKNOWN')}({value})"


def _switch(value, enabled="ON", disabled="OFF"):
    return "--" if value is None else enabled if value else disabled


def _named(**values):
    return "  ".join(f"{name}={_value(value)}" for name, value in values.items())


def _sensor_bit(raw, bit):
    return None if raw is None else bool(raw & (1 << bit))


def _quality(raw, full=False):
    if raw is None:
        return "--"
    names = [name for bit, name in QUALITY if raw & bit]
    if raw & 0x80:
        names.append("UNKNOWN_BIT_0x80")
    if full:
        return "+".join(names or ["NONE"]) + f" (0x{raw:02X})"
    # One readable reason plus the complete raw mask; detail retains all flags.
    priority = (4, 8, 32, 2, 16, 1, 64)
    name = next((name for bit in priority for flag, name in QUALITY
                 if bit == flag and raw & bit), "UNKNOWN" if raw else "NONE")
    return f"{name} 0x{raw:02X}"


def _laser_cells(node):
    group = node.get("group")
    distance = node.get("minimum_distance_mm")
    return {
        "Node": node.get("node_id"),
        "Slot": node.get("legacy_slot"),
        "Group": "--" if group is None else f"GR{group + 1}:{group}",
        "Request": _switch(node.get("requested_enable")),
        "Online": _switch(node.get("online"), "ONLINE", "OFFLINE"),
        "NMT": _enum(node.get("nmt_state"), NMT),
        "Configured": _switch(node.get("configured"), "YES", "NO"),
        "Contract": _switch(node.get("contract_verified"), "YES", "NO"),
        "Warning": _enum(node.get("warning"), WARNING),
        "Quality": _quality(node.get("quality")),
        "Min mm": "NO RANGE" if distance == 65535 else distance,
        "EMCY": "--" if node.get("emcy_code") is None else f"0x{node['emcy_code']:04X}",
        "HB ms": node.get("heartbeat_age_ms"),
        "TPDO ms": node.get("tpdo_age_ms"),
        "Cfg err": _switch(node.get("config_error"), "ERROR", "NONE"),
        "Applied ver": node.get("applied_version"),
    }


def _grid(headers, rows, widths):
    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"

    def line(row):
        cells = []
        for value, width in zip(row, widths):
            text = _value(value)
            if len(text) > width:
                text = text[:max(0, width - 1)] + "~"
            cells.append(f" {text:<{width}} ")
        return "|" + "|".join(cells) + "|"

    return [border, line(headers), border, *(line(row) for row in rows), border]


def _laser_grid(sample, width):
    nodes = (sample.get("laser") or [])[:10]
    nodes += [{} for _ in range(10 - len(nodes))]
    if width >= 155:
        columns = [
            ("Node", 4), ("Slot", 4), ("Group", 5), ("Request", 7), ("Online", 7),
            ("NMT", 14), ("Configured", 10), ("Warning", 12), ("Quality", 18),
            ("Min mm", 8), ("EMCY", 6), ("HB ms", 7), ("TPDO ms", 7),
        ]
        for name, size in (("Contract", 8), ("Cfg err", 7), ("Applied ver", 11)):
            if sum(size for _, size in columns) + 3 * len(columns) + 1 + size + 3 <= width:
                columns.append((name, size))
    else:
        columns = [
            ("Node", 4), ("Group", 5), ("Request", 7), ("Online", 7),
            ("Warning", 11), ("Min mm", 8),
        ]
        if width >= 95:
            columns.append(("Quality", 18))
    rows = [tuple(_laser_cells(node)[name] for name, _ in columns) for node in nodes]
    return _grid(tuple(name for name, _ in columns), rows, tuple(size for _, size in columns))


def _overview_pairs(sample):
    encoder, imu, qr, inputs, sd, music = (
        sample.get(key) or {} for key in ("encoder", "imu", "qr", "inputs", "sd", "music")
    )
    buttons = inputs.get("buttons") or {}
    raw = inputs.get("lift_sensors_raw")
    angles = imu.get("angle_deg") or (None, None, None)
    left = [
        ("Control mode", _enum(inputs.get("mode"), MODE)),
        ("Vehicle state", _enum(inputs.get("status"), VEHICLE)),
        ("RUN button", _switch(buttons.get("run"), "PRESSED", "RELEASED")),
        ("STOP button", _switch(buttons.get("stop"), "PRESSED", "RELEASED")),
        ("E-stop button", _switch(buttons.get("estop"), "PRESSED", "RELEASED")),
        ("Lift buttons", _named(UP=_switch(buttons.get("lift_up"), "PRESSED", "RELEASED"),
                               DOWN=_switch(buttons.get("lift_down"), "PRESSED", "RELEASED"))),
        ("Lift optical", _named(HEAD=_switch(_sensor_bit(raw, 0), "ACTIVE", "INACTIVE"),
                               TAIL=_switch(_sensor_bit(raw, 1), "ACTIVE", "INACTIVE"))),
        ("Lift limits", _named(TOP=_switch(_sensor_bit(raw, 2), "ACTIVE", "INACTIVE"),
                              BOTTOM=_switch(_sensor_bit(raw, 3), "ACTIVE", "INACTIVE"))),
        ("Protection inputs", _named(Overcurrent=_switch(inputs.get("overcurrent"), "ACTIVE", "CLEAR"),
                                    Estop=_switch(inputs.get("combined_estop"), "ACTIVE", "CLEAR"))),
        ("SD card / audio", _named(SD=_enum(sd.get("status"), SD_STATE),
                                  Audio=_enum(music.get("state"), {0: "STOPPED", 1: "PLAYING"}))),
    ]
    right = [
        ("Encoder delta L/R", _named(Left=encoder.get("left_delta"), Right=encoder.get("right_delta"))),
        ("Encoder total pulses", _named(Left=encoder.get("left_total"), Right=encoder.get("right_total"))),
        ("Wheel speed (m/s)", _named(Left=encoder.get("left_mps"), Right=encoder.get("right_mps"))),
        ("IMU angles (deg)", _named(X=angles[0], Y=angles[1], Z=angles[2])),
        ("IMU status", _named(Link=_enum(imu.get("comm_error"), SUCCESS),
                               Sensor=_enum(imu.get("sensor_error"), SUCCESS))),
        ("QR detection", _switch(qr.get("detect"), "DETECTED", "NOT DETECTED")),
        ("QR current code", qr.get("code") if qr.get("detect") else "--"),
        ("Last QR route code", qr.get("last_route_code")),
        ("QR position / angle", _named(
            X_mm=qr.get("x_mm") if qr.get("detect") else None,
            Y_mm=qr.get("y_mm") if qr.get("detect") else None,
            Deg=qr.get("angle_deg") if qr.get("detect") else None)),
        ("QR status", _named(Link=_enum(qr.get("comm_error"), SUCCESS),
                              Reader=_enum(qr.get("reader_error"), SUCCESS))),
    ]
    return left, right


def _dashboard(state, width):
    sample = state.get("sample") or {}
    left, right = _overview_pairs(sample)
    half = (width - 3) // 2
    label_width = 25
    value_width = half - label_width - 7
    left_table = _grid(("System / inputs", "Value"), left, (label_width, value_width))
    right_table = _grid(("Sensors", "Value"), right, (label_width, value_width))
    content = [f"{a:<{half}}   {b}" for a, b in zip(left_table, right_table)]
    lasers = sample.get("laser")
    online = sum(bool(n.get("online")) for n in lasers) if lasers is not None else "--"
    content += [f"10 LASER CANOPEN | online {online}/10 | individual node state / raw warnings",
                *_laser_grid(sample, width),
                "Group=GRn:index; configure group uses index 0..5. Request is commanded, not optical feedback.",
                "Warning: CLEAR/SLOW/STOP/OPTICAL. Quality is decoded with raw hex; all flags on detail pages."]
    return content


def _value(value):
    if value is None:
        return "--"
    if isinstance(value, bool):
        return "YES" if value else "NO"
    if isinstance(value, float):
        return f"{value:.3f}" if math.isfinite(value) else "--"
    if isinstance(value, (list, tuple)):
        return " / ".join(_value(item) for item in value)
    return str(value).replace("\n", " ").replace("\r", " ").replace("\x1b", "")


def _joined(*values):
    return " / ".join(_value(value) for value in values)


def _sections(state):
    sample = state.get("sample") or {}
    encoder = sample.get("encoder") or {}
    imu = sample.get("imu") or {}
    qr = sample.get("qr") or {}
    inputs = sample.get("inputs") or {}
    buttons = inputs.get("buttons") or {}
    sd = sample.get("sd") or {}
    music = sample.get("music") or {}
    lasers = sample.get("laser")
    left, right = _overview_pairs(sample)
    overview = left + right
    pairs = ("Parameter", "Value")
    sections = [("Overview", pairs, overview)]

    def fields(title, data, labels):
        rows = []
        for key, label in labels:
            value = data.get(key)
            if title in ("IMU", "QR camera") and key in ("comm_error", "sensor_error", "reader_error"):
                value = _enum(value, SUCCESS)
            elif title == "Digital inputs" and key == "mode":
                value = _enum(value, MODE)
            elif title == "Digital inputs" and key == "status":
                value = _enum(value, VEHICLE)
            elif title == "SD card" and key == "status":
                value = _enum(value, SD_STATE)
            elif title == "Audio" and key == "state":
                value = _enum(value, {0: "STOPPED", 1: "PLAYING"})
            elif title == "QR camera" and key == "detect":
                value = _switch(value, "DETECTED", "NOT DETECTED")
            elif title == "QR camera" and key == "code" and not qr.get("detect"):
                value = "--"
            elif title == "QR camera" and key in ("x_mm", "y_mm", "angle_deg") and not qr.get("detect"):
                value = "--"
            rows.append((label, value))
        sections.append((title, pairs, rows))

    fields("Encoder", encoder, (
        ("left_delta", "Left cycle pulses"), ("right_delta", "Right cycle pulses"),
        ("left_total", "Left total pulses"), ("right_total", "Right total pulses"),
        ("left_mps", "Left velocity (m/s)"), ("right_mps", "Right velocity (m/s)"),
        ("sample_tick", "Source time (ms)"), ("sample_sequence", "Source sequence"),
    ))
    fields("IMU", imu, (
        ("angle_deg", "Angles XYZ (deg)"), ("comm_error", "Communication status"),
        ("sensor_error", "Sensor status"), ("has_sample", "Has sample"),
        ("sequence", "Source sequence"), ("sample_tick", "Source time (ms)"),
        ("observed_tick", "Observation time (ms)"),
    ))
    fields("QR camera", qr, (
        ("detect", "Detected"), ("repair", "Repair flag"), ("code", "Current QR code"),
        ("last_route_code", "Last accepted route code"),
        ("x_mm", "X (mm)"), ("y_mm", "Y (mm)"), ("angle_deg", "Angle (deg)"),
        ("comm_error", "Communication status"), ("reader_error", "Reader status"),
        ("has_frame", "Has frame"), ("has_detection", "Has accepted detection"),
        ("frame_sequence", "Frame sequence"), ("sample_sequence", "Sample sequence"),
        ("frame_tick", "Frame source time (ms)"),
        ("last_detect_tick", "Last detect time (ms)"),
        ("observed_tick", "Observation time (ms)"),
    ))
    fields("Digital inputs", inputs, (
        ("mode", "Control mode"), ("status", "Vehicle status"),
        ("lift_sensors_raw", "Lift sensors bitmap"),
        ("overcurrent", "Overcurrent"), ("combined_estop", "Combined E-stop"),
        ("remote_bits", "Remote input bitmap"),
        ("remote_sample_tick", "Remote source time (ms)"),
        ("observed_tick", "Observation time (ms)"),
    ))
    sections[-1][2].extend((name, _switch(buttons.get(key), "PRESSED", "RELEASED")) for key, name in (
        ("run", "RUN button"), ("stop", "STOP button"), ("estop", "E-stop button"),
        ("lift_up", "Lift UP button"), ("lift_down", "Lift DOWN button"),
    ))
    raw_lift = inputs.get("lift_sensors_raw")
    sections[-1][2].extend(
        (label, _switch(_sensor_bit(raw_lift, bit), "ACTIVE", "INACTIVE"))
        for bit, label in enumerate(("Head optical", "Tail optical", "Upper limit", "Lower limit"))
    )
    fields("SD card", sd, (
        ("status", "SD status"), ("mount_result", "Mount result"),
        ("param_result", "Parameter file result"), ("route_result", "Route file result"),
        ("bytes_read", "Last bytes read"), ("bytes_written", "Last bytes written"),
        ("valid_fields", "Available fields bitmap"),
        ("observed_tick", "Observation time (ms)"),
    ))
    fields("Audio", music, (
        ("state", "Playback state"), ("track", "Track"), ("volume", "Volume"),
        ("valid_fields", "Available fields bitmap"),
        ("observed_tick", "Observation time (ms)"),
    ))

    # Keep ten rows even before the first reply so pages do not move as data arrives.
    nodes = (lasers or [])[:10]
    nodes = nodes + [{} for _ in range(10 - len(nodes))]
    for title, columns in (
        ("Laser CANopen", (
            ("node_id", "Node"), ("group", "Group"), ("requested_enable", "Req"),
            ("online", "Online"), ("nmt_state", "NMT"), ("warning", "Warn"),
            ("quality", "Qual"), ("minimum_distance_mm", "Dist mm"), ("emcy_code", "EMCY"),
        )),
        ("Laser health: Cfg=configured, Ctr=contract verified", (
            ("node_id", "Node"), ("legacy_slot", "Slot"), ("configured", "Cfg"),
            ("contract_verified", "Ctr"), ("config_error", "Err"),
            ("heartbeat_age_ms", "HB ms"), ("tpdo_age_ms", "TPDO ms"),
            ("quality", "Quality flags"),
        )),
        ("Laser detail: Req=requested enable, ages are milliseconds", (
            ("node_id", "Node"), ("has_sample", "Sample"),
            ("emcy_active", "EMCY active"), ("emcy_register", "EMCY reg"),
            ("applied_version", "Applied ver"), ("has_heartbeat", "Heartbeat"),
        )),
    ):
        rows = []
        for node in nodes:
            display = _laser_cells(node)
            aliases = {
                "node_id": "Node", "legacy_slot": "Slot", "group": "Group",
                "requested_enable": "Request", "online": "Online", "nmt_state": "NMT",
                "configured": "Configured", "contract_verified": "Contract",
                "warning": "Warning", "minimum_distance_mm": "Min mm",
                "emcy_code": "EMCY", "config_error": "Cfg err",
            }
            rows.append(tuple(
                _quality(node.get(key), full=True) if key == "quality" else
                display[aliases[key]] if key in aliases else node.get(key)
                for key, _ in columns
            ))
        sections.append((title, tuple(label for _, label in columns), rows))
    return sections


def _table(headers, rows, available_width):
    cells = [[_value(value) for value in row] for row in rows]
    widths = [
        max(len(header), *(len(row[index]) for row in cells))
        for index, header in enumerate(headers)
    ]
    if len(headers) == 2:
        widths[0] = min(28, (available_width - 7) // 2)
        widths[1] = available_width - 7 - widths[0]
    elif sum(widths) + 3 * len(widths) + 1 > available_width:
        # Narrow terminals retain every field by switching to name/value rows.
        expanded = [
            (f"Node {_value(row[0])}: {header}", value)
            for row in rows for header, value in zip(headers[1:], row[1:])
        ]
        return _table(("Parameter", "Value"), expanded, available_width)
    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"

    def line(row):
        return "|" + "|".join(
            f" {_value(value)[:width]:<{width}} " for value, width in zip(row, widths)
        ) + "|"

    body = []
    for row in rows:
        wrapped = [
            textwrap.wrap(_value(value), width=width, break_on_hyphens=False) or [""]
            for value, width in zip(row, widths)
        ]
        body.extend(line(parts) for parts in zip_longest(*wrapped, fillvalue=""))
    return border, line(headers), body


def _navigation_footer(width):
    if width >= 70:
        return "l: lasers  h: health  o: overview | Left/Right: page | q: exit"
    if width >= 48:
        return "l:laser h:health o:home | arrows:page q:quit"
    return "l:laser h:health o:home q:quit"


def diagnostics_pages(state, columns=80, lines=24):
    """Render bounded pages; observation age is distinct from source freshness."""
    width = max(0, columns - 1)
    if columns < 32 or lines < 10:
        return [[text[:width] for text in ("Resize terminal: minimum 32x10", "q: quit")][:lines]]
    body_height = lines - 8
    pages = []
    sections = _sections(state)
    if columns >= 160:
        dashboard = _dashboard(state, width)
        if len(dashboard) + 4 <= lines:
            pages.append(("Dashboard", dashboard))
            sections = sections[1:]
    if not pages:
        title, headers, rows = sections.pop(0)
        border, heading, body = _table(headers, rows, width)
        for start in range(0, len(body), body_height):
            pages.append((title, [border, heading, border,
                                  *body[start:start + body_height], border]))
    if width >= 67 and lines >= 24:
        laser = _laser_grid(state.get("sample") or {}, width)
        laser += ["Request=commanded ON/OFF; Group=GRn:index (CLI group uses index 0..5).",
                  "Warning is raw: CLEAR / SLOW / STOP / OPTICAL. NO RANGE=0xFFFF.",
                  "l: laser | h: health/quality | o: overview; -- unavailable"]
        pages.append(("Laser CANopen", laser))
        sections = [section for section in sections if section[0] != "Laser CANopen"]
    for title, headers, rows in sections:
        border, heading, body = _table(headers, rows, width)
        for start in range(0, len(body), body_height):
            pages.append((title, [border, heading, border,
                                  *body[start:start + body_height], border]))
    running = "yes" if state.get("running") else "no"
    summary = (f"running={running} | {state.get('rate') or '--'} | "
               f"{_value(state.get('measured_hz'))} Hz | RX {state.get('received', 0)}")
    age_error = (f"Observed age: {_value(state.get('cache_age_s'))} s | "
                 f"Error: {state.get('error') or 'none'}")
    result = []
    for index, (title, body) in enumerate(pages):
        heading = (f"B300 SERVICE DIAGNOSTICS | {title} | {index + 1}/{len(pages)}"
                   if columns >= 80 else f"{title} | {index + 1}/{len(pages)}")
        result.append([text[:width] for text in (
            heading,
            summary, age_error, *body,
            _navigation_footer(width),
        )])
    return result


VIEW_TITLES = {
    "overview": ("Dashboard", "Overview"),
    "laser": ("Laser CANopen",),
    "health": ("Laser health",),
    "laser_detail": ("Laser detail",),
    "encoder": ("Encoder",), "imu": ("IMU",), "qr": ("QR camera",),
    "inputs": ("Digital inputs",), "sd": ("SD card",), "audio": ("Audio",),
}


def page_for_view(pages, view):
    """Find a sensor group again after responsive pagination changes."""
    return next((i for i, rendered in enumerate(pages)
                 if rendered and any(title in rendered[0]
                                     for title in VIEW_TITLES.get(view, ()))), 0)


def _view_for_page(page):
    return next((view for view, titles in VIEW_TITLES.items()
                 if page and any(title in page[0] for title in titles)), "overview")


def format_diagnostics(state):
    """One static table dump for diag status; watch uses fixed screen pages."""
    return "\n\n".join("\n".join(page) for page in diagnostics_pages(state))


def handle_watch_suspend():
    """Deliver Ctrl+Z as input while curses owns the terminal."""
    fd = sys.stdin.fileno()
    settings = termios.tcgetattr(fd)
    settings[6][termios.VSUSP] = os.fpathconf(fd, "PC_VDISABLE")
    termios.tcsetattr(fd, termios.TCSANOW, settings)


def watch_diagnostics(monitor, initial_view="overview", *, controls=None):
    """Update a curses screen in place; only reads the existing monitor cache."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        if controls is not None:
            raise ValueError("Keyboard control needs an interactive terminal")
        print(format_diagnostics(monitor.status()))
        return
    import curses

    def read_control_keys(screen, key):
        # Drain pending input before driving so STOP/exit wins over older keys.
        keys = []
        screen.timeout(0)
        try:
            for _ in range(64):
                if key == curses.ERR:
                    return keys
                keys.append(key)
                key = screen.getch()
            if key != curses.ERR:
                keys.append(ord(" "))  # An overflowing input queue stops motion.
            return keys
        finally:
            screen.timeout(35)

    def draw(screen):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        handle_watch_suspend()
        screen.keypad(True)
        screen.timeout(35 if controls else 500)
        if controls is not None and hasattr(curses, "set_escdelay"):
            curses.set_escdelay(25)
        disconnect = None
        if controls is not None:
            disconnect = select.poll()
            disconnect.register(sys.stdin.fileno(), select.POLLHUP | select.POLLERR | select.POLLNVAL)
        colors = palette(curses)
        page = 0
        view = initial_view
        previous_size = None
        previous_view = initial_view
        while monitor.status()["running"]:
            # Readline can retain SIGWINCH handling after input() returns.
            # Poll the PTY size as well, so resizing does not depend on that signal.
            try:
                terminal = os.get_terminal_size(sys.stdout.fileno())
                if terminal.lines > 0 and terminal.columns > 0 and (
                    terminal.lines, terminal.columns
                ) != screen.getmaxyx():
                    curses.resizeterm(terminal.lines, terminal.columns)
            except (OSError, curses.error):
                pass
            height, width = screen.getmaxyx()
            pages = diagnostics_pages(monitor.status(), width, height - (2 if controls else 0))
            if previous_size is not None and previous_size != (height, width):
                page = page_for_view(pages, previous_view)
            if view is not None:
                page = page_for_view(pages, view)
                view = None
            page = min(page, len(pages) - 1)
            previous_size = (height, width)
            previous_view = _view_for_page(pages[page])
            screen.erase()
            headers = ()
            content = pages[page]
            if controls is not None:
                content = content[:-1] + controls.footer()
            for row, text in enumerate(content):
                table_header = (
                    row > 0 and row + 1 < len(content) and "|" in text
                    and not is_border(text) and is_border(content[row - 1])
                    and is_border(content[row + 1])
                )
                if table_header:
                    headers = tuple(cell.strip() for cell in text.split("|")[1:-1])
                if row == 0 or table_header or text.startswith("10 LASER CANOPEN"):
                    segments = [(text, "heading")]
                elif is_border(text) or text.startswith(("Group=", "Warning:", "Request=", "l:")):
                    segments = [(text, "muted")]
                else:
                    segments = state_segments(text, headers)
                column = 0
                try:
                    for fragment, role in segments:
                        remaining = width - 1 - column
                        if remaining <= 0:
                            break
                        screen.addnstr(row, column, fragment, remaining, colors[role])
                        column += len(fragment)
                except curses.error:
                    # A resize can occur between getmaxyx() and drawing.
                    break
            screen.refresh()
            key = screen.getch()
            if controls is None:
                if key in (26, ord("q"), ord("Q")):
                    break
                keys = (key,)
            else:
                if disconnect.poll(0):
                    break
                keys = read_control_keys(screen, key)
                if 26 in keys or 27 in keys:
                    break
                if ord(" ") in keys:
                    curses.flushinp()
                    controls.key(" ")
                    curses.flushinp()
                    continue
                if controls.discard_stale_input():
                    curses.flushinp()
                    continue

            for key in keys:
                if controls is not None:
                    if controls.discard_stale_input():
                        curses.flushinp()
                        break
                    ch = {curses.KEY_UP: "up", curses.KEY_DOWN: "down",
                          curses.KEY_LEFT: "left", curses.KEY_RIGHT: "right"}.get(key)
                    if ch is None and 0 <= key < 128:
                        ch = chr(key).lower()
                    if ch is not None and controls.key(ch):
                        continue
                if key in (curses.KEY_RIGHT, curses.KEY_NPAGE, ord("n")):
                    page = (page + 1) % len(pages)
                elif key in (curses.KEY_LEFT, curses.KEY_PPAGE, ord("p")):
                    page = (page - 1) % len(pages)
                elif key in (ord("l"), ord("h"), ord("o")):
                    view = {ord("l"): "laser", ord("h"): "health", ord("o"): "overview"}[key]
            if controls is not None:
                controls.tick()

    curses.wrapper(draw)
