"""Terminal-only presentation of reported state; no health or control decisions."""
import os
import re


TOKENS = re.compile(
    r"(?<![\w.])(?:NO RANGE|NOT DETECTED|UNKNOWN_BIT_0x[0-9A-Fa-f]+|"
    r"[A-Z][A-Z_-]*(?:\(\d+\))?|0x[0-9A-Fa-f]+|[-+]?\d+(?:\.\d+)?|\|)(?![\w.])"
)


def is_border(text):
    return bool(text.strip()) and set(text.strip()) <= set("+-| ")


def _role(token, label):
    root = token.split("(", 1)[0]
    label = label.lower().strip()
    if label in ("emcy active", "combined e-stop", "e-stop button", "overcurrent"):
        if root in ("YES", "ACTIVE", "PRESSED", "1"):
            return "bad"
        if root in ("NO", "CLEAR", "RELEASED", "0"):
            return "good"
    if label in ("configured", "contract", "cfg", "ctr", "sample", "heartbeat"):
        if root == "YES":
            return "good"
        if root == "NO":
            return "warn"
    if label == "cfg err" and root == "NONE":
        return "good"
    if label in ("emcy", "emcy reg") and token.startswith("0x"):
        return "good" if int(token, 16) == 0 else "warn"
    if token in ("STOP(2)", "E-STOP(2)") or root in (
        "ERROR", "OFFLINE", "SENSOR_FAULT", "UNCONFIGURED",
    ):
        return "bad"
    if root in ("OPTICAL", "SLOW", "STALE", "WAIT_FRAME", "PARTIAL", "PRE-OP", "BOOTUP"):
        return "warn"
    if root in ("OK", "ONLINE", "OPERATIONAL", "READY", "CLEAR", "VALID", "DETECTED"):
        return "good"
    if root in (
        "OFF", "DISABLED", "UNKNOWN", "NO RANGE", "NOT DETECTED", "NONE",
        "INACTIVE", "RELEASED", "STOP", "STOPPED",
    ) or root.startswith("UNKNOWN_BIT"):
        return "muted"
    if token == "|":
        return "muted"
    return "value"


def state_segments(text, headers=()):
    """Preserve every character; attach visual roles to complete reported tokens."""
    result = []
    offset = 0
    cells = text.split("|")[1:-1]
    for match in TOKENS.finditer(text):
        if match.start() > offset:
            result.append((text[offset:match.start()], "normal"))
        column = text[:match.start()].count("|") - 1
        label = headers[column].strip() if 0 <= column < len(headers) else ""
        if label.lower() == "value" and column > 0 and column <= len(cells):
            label = cells[column - 1].strip()
        # Named protection values share a cell in the compact overview.
        assignment = text[max(0, match.start() - 14):match.start()]
        if assignment.endswith("Overcurrent=") or assignment.endswith("Estop="):
            label = "overcurrent" if assignment.endswith("Overcurrent=") else "combined e-stop"
        result.append((match.group(), _role(match.group(), label)))
        offset = match.end()
    if offset < len(text):
        result.append((text[offset:], "normal"))
    return result


def palette(curses):
    """Use terminal default background; readable emphasis remains without color."""
    roles = {
        "normal": curses.A_NORMAL, "muted": curses.A_DIM,
        "heading": curses.A_BOLD, "value": curses.A_NORMAL,
        "good": curses.A_BOLD, "warn": curses.A_BOLD,
        "bad": curses.A_BOLD | curses.A_REVERSE,
    }
    if "NO_COLOR" in os.environ or not curses.has_colors():
        return roles
    try:
        curses.start_color()
        background = curses.COLOR_BLACK
        try:
            curses.use_default_colors()
            background = -1
        except curses.error:
            pass
        for pair, foreground in enumerate((
            curses.COLOR_CYAN, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED,
        ), 1):
            curses.init_pair(pair, foreground, background)
        roles.update(
            heading=curses.color_pair(1) | curses.A_BOLD,
            value=curses.color_pair(1),
            good=curses.color_pair(2) | curses.A_BOLD,
            warn=curses.color_pair(3) | curses.A_BOLD,
            bad=curses.color_pair(4) | curses.A_BOLD,
        )
    except curses.error:
        pass
    return roles
