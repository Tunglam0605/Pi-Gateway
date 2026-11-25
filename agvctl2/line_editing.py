"""Local command completion; inspecting or completing text never sends commands."""
import sys


COMMANDS = {
    "help": {},
    "exit": {},
    "move": {name: {} for name in ("F", "B", "L", "R", "S")},
    "lift": {name: {} for name in ("up", "down", "stop", "status")},
    "lamp": {name: {} for name in ("left", "right", "both", "head", "tail", "off")},
    "param": {"app": {"version": {}}},
    "diag": {
        "start": {},
        "status": {},
        "watch": {name: {} for name in ("overview", "laser", "health", "control")},
        "stop": {},
        "help": {},
    },
    "laser": {
        "status": {},
        "locate": {},
        "cancel": {},
        "configure": {"node": {}, "group": {}},
        "help": {},
    },
}


def completion_matches(prefix, text):
    """Return valid keywords for the cursor's command position."""
    choices = COMMANDS
    for token in prefix.split():
        choices = choices.get(token, {})
    return sorted(word for word in choices if word.startswith(text))


def configure_line_editing():
    """Enable Tab and in-session history only for an interactive terminal."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return
    try:
        import readline
    except ImportError:
        return

    matches = []

    def complete(text, state):
        nonlocal matches
        if state == 0:
            line = readline.get_line_buffer()
            begin = readline.get_begidx()
            end = readline.get_endidx()
            suffix = "" if end < len(line) and line[end].isspace() else " "
            matches = [word + suffix for word in completion_matches(line[:begin], text)]
        return matches[state] if state < len(matches) else None

    readline.set_completer_delims(" \t\n")
    readline.set_completer(complete)
    if "libedit" in (readline.__doc__ or ""):
        readline.parse_and_bind("bind ^I rl_complete")
    else:
        readline.parse_and_bind("tab: complete")
        readline.parse_and_bind("set show-all-if-ambiguous on")
    readline.set_history_length(200)
