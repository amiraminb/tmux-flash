#!/usr/bin/env python3
"""Character hints for tmux copy mode. Uses only the Python standard library."""

import curses
import os
import re
import select
import signal
import subprocess
import sys
import termios
import time
import tty
import unicodedata
from dataclasses import dataclass


LABELS = "asfghjklqwertuiozxvbnm"
STATE = "#{pane_in_mode} #{pane_width} #{pane_height} #{scroll_position}"
SGR = re.compile(r"(\x1b\[[0-9;:]*m)")
RESET = "\x1b[0m"
DIM = "\x1b[2m"
SELECTION = ("#{selection_present} #{selection_active} #{selection_mode} #{rectangle_toggle} "
             "#{selection_start_x} #{selection_start_y} #{selection_end_x} #{selection_end_y} "
             "#{e|-:#{history_size},#{scroll_position}} #{mode-style}")
COLORS = {name: index for index, name in enumerate(
    ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"))}
ATTRIBUTES = {"bold": "1", "dim": "2", "italics": "3", "underscore": "4", "blink": "5",
              "reverse": "7", "strikethrough": "9"}


def tmux(*args):
    return subprocess.check_output(
        ["tmux", *map(str, args)], text=True, encoding="utf-8", stderr=subprocess.PIPE
    )


def assign_labels(matches):
    """Give the nearest matches one key; the last letters become two-key prefixes."""
    extra = max(0, len(matches) - len(LABELS))
    prefixes = min(len(LABELS), -(-extra // (len(LABELS) - 1)))
    singles = LABELS[:len(LABELS) - prefixes]
    doubles = (prefix + key for prefix in reversed(LABELS[len(singles):]) for key in LABELS)
    return dict(zip([*singles, *doubles], matches))


def char_width(char):
    if unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def cells(line):
    """Yield (column, text, width), keeping combining marks with their base."""
    column = 0
    text = ""
    width = 0
    for char in line:
        size = char_width(char)
        if size == 0:
            text += char
            continue
        if text:
            yield column, text, width
            column += width
        text, width = char, size
    if text:
        yield column, text, width


def color_code(value, foreground):
    base = 30 if foreground else 40
    value = value.removeprefix("theme")
    if value == "default":
        return f"{base + 9}"
    if re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        red, green, blue = (int(value[index:index + 2], 16) for index in (1, 3, 5))
        return f"{base + 8};2;{red};{green};{blue}"
    if match := re.fullmatch(r"colou?r(\d{1,3})", value):
        return f"{base + 8};5;{match.group(1)}"
    bright = value.startswith("bright")
    if (name := value.removeprefix("bright")) in COLORS:
        return f"{base + (60 if bright else 0) + COLORS[name]}"
    return None


# Copy mode paints its selection with the mode-style option; mirror it so the overlay matches.
def style_sgr(style):
    codes = []
    for part in re.split(r"[,\s]+", style.strip()):
        key, _, value = part.partition("=")
        code = color_code(value, key == "fg") if key in ("fg", "bg") else ATTRIBUTES.get(key)
        if code:
            codes.append(code)
    return f"\x1b[{';'.join(codes)}m" if codes else "\x1b[7m"


@dataclass(frozen=True)
class Selection:
    mode: str
    start: tuple
    end: tuple
    follows: bool
    sgr: str

    # Char selections keep the anchor in start. Line selections are sorted, so the
    # anchor is the row that is not the cursor's. Rows are viewport rows.
    @classmethod
    def parse(cls, text, cursor):
        present, active, mode, rectangle, *edges, top, style = text.split(" ", 9)
        if "1" not in (present, active):
            return None
        try:
            start_x, start_y, end_x, end_y, top = map(int, (*edges, top))
        except ValueError:
            return None
        start, end = (start_y - top, start_x), (end_y - top, end_x)
        follows = active == "1"
        if rectangle == "1":
            mode = "rectangle"
        elif follows and mode == "line":
            start = (start[0] if start[0] != cursor[0] else end[0], 0)
        return cls(mode, start, end, follows, style_sgr(style))

    def contains(self, row, column, end):
        first, last = self.start, end if self.follows else self.end
        if self.mode == "line":
            return min(first[0], last[0]) <= row <= max(first[0], last[0])
        if self.mode == "rectangle":
            return (min(first[0], last[0]) <= row <= max(first[0], last[0])
                    and min(first[1], last[1]) <= column <= max(first[1], last[1]))
        first, last = sorted((first, last))
        return first <= (row, column) <= last


@dataclass(frozen=True)
class Match:
    row: int
    column: int
    step: int


@dataclass
class Snapshot:
    state: str
    width: int
    height: int
    lines: list
    ansi_lines: list
    cursor_x: int
    cursor_y: int
    selection: "Selection | None" = None

    @classmethod
    def capture(cls, pane):
        # -M reads copy mode's frozen backing grid. Offset it by the current
        # scroll position, rather than accidentally searching the live bottom.
        output = tmux(
            "display-message", "-p", "-t", pane,
            STATE + " #{copy_cursor_x} #{copy_cursor_y}", ";",
            "display-message", "-p", "-t", pane, SELECTION, ";",
            "capture-pane", "-p", "-e", "-M", "-t", pane,
            "-S", "#{e|-:0,#{scroll_position}}",
            "-E", "#{e|-:#{e|-:#{pane_height},1},#{scroll_position}}",
        )
        metadata, selection, content = output.split("\n", 2)
        state, cursor_x, cursor_y = metadata.rsplit(" ", 2)
        mode, width, height, _ = map(int, state.split())
        if not mode:
            raise ValueError("enter copy mode first")
        ansi_lines = content.split("\n")[:height]
        cursor = (int(cursor_y), int(cursor_x))
        return cls(state, width, height, [SGR.sub("", line) for line in ansi_lines], ansi_lines,
                   cursor[1], cursor[0], Selection.parse(selection, cursor))

    def matches(self, query):
        return [
            Match(row, column, step)
            for row, line in enumerate(self.lines)
            for step, (column, text, _) in enumerate(cells(line))
            if column < self.width and text.startswith(query)
        ]

    def find(self, query, direction):
        # Capture order is already screen reading order. Skip the character
        # under the cursor, then take the next match in the requested direction.
        cursor = self.cursor_y * self.width + self.cursor_x
        matches = [match for match in self.matches(query)
                   if direction * (match.row * self.width + match.column - cursor) > 0]
        if direction < 0:
            matches.reverse()
        if not matches:
            return None, {}
        return matches[0], assign_labels(matches[1:])


def restyle(old, new, styles, selection):
    if old == (False, False) and new == (True, False):
        return DIM
    return RESET + "".join(styles) + paint(new, selection)


def paint(state, selection):
    dimmed, selected = state
    return selection.sgr if selected else DIM if dimmed else ""


def render_frame(snapshot, direction, hints=None, anchor=None, cursor=True):
    """Paint a complete frame without clearing or switching terminal screens."""
    output = ["\x1b[?2026h\x1b[?25l\x1b[?7l", RESET]
    original_styles = []
    state = (False, False)
    selection = snapshot.selection
    end = (anchor.row, anchor.column) if anchor else (snapshot.cursor_y, snapshot.cursor_x)
    origin = snapshot.cursor_y * snapshot.width + snapshot.cursor_x
    for row, line in enumerate(snapshot.ansi_lines):
        output.append(f"\x1b[{row + 1};1H")
        column = 0
        tokens = SGR.split(line)
        # Explicit padding removes old labels without an intermediate blank frame.
        tokens.append(" " * max(0, snapshot.width - sum(w for _, _, w in cells(snapshot.lines[row]))))
        for token in tokens:
            if SGR.fullmatch(token):
                if token in (RESET, "\x1b[m") or token.startswith("\x1b[0;"):
                    original_styles.clear()
                original_styles.append(token)
                output.append(token)
                output.append(paint(state, selection) if state != (False, False) else "")
                continue
            for _, text, width in cells(token):
                if column + width > snapshot.width:
                    break
                wanted = (direction * (row * snapshot.width + column - origin) > 0,
                          selection is not None and selection.contains(row, column, end))
                if wanted != state:
                    output.append(restyle(state, wanted, original_styles, selection))
                    state = wanted
                output.append(text)
                column += width
    hints = hints or {}
    taken = {(match.row, match.column) for match in [*hints.values(), anchor] if match}
    for label, match in hints.items():
        output.append(f"\x1b[{match.row + 1};{match.column + 1}H{RESET}\x1b[1;7m\x1b[35m{label[0]}")
        beside = (match.row, match.column + 1)
        if label[1:] and beside[1] < snapshot.width and beside not in taken:
            output.append(f"\x1b[36m{label[1:]}")
    row, column = end
    if anchor is not None:
        selected = selection.sgr if selection is not None and selection.contains(row, column, end) else ""
        for x, text, _ in cells(snapshot.lines[row]):
            if x == column:
                output.append(f"\x1b[{row + 1};{column + 1}H{RESET}{selected}\x1b[1m{text}")
                break
    show = "\x1b[?25h" if cursor else ""
    output.append(f"{RESET}\x1b[{row + 1};{min(column, snapshot.width - 1) + 1}H{show}\x1b[?2026l")
    return "".join(output)


class Terminal:
    """Raw input and buffered ANSI output; never enter/leave an alternate screen."""

    KEYS = {
        b"\x1b[A": curses.KEY_UP, b"\x1b[B": curses.KEY_DOWN,
        b"\x1b[C": curses.KEY_RIGHT, b"\x1b[D": curses.KEY_LEFT,
        b"\x1b[H": curses.KEY_HOME, b"\x1b[F": curses.KEY_END,
        b"\x1b[1~": curses.KEY_HOME, b"\x1b[4~": curses.KEY_END,
        b"\x1b[2~": curses.KEY_IC, b"\x1b[3~": curses.KEY_DC,
        b"\x1b[5~": curses.KEY_PPAGE, b"\x1b[6~": curses.KEY_NPAGE,
        b"\x1bOP": curses.KEY_F1, b"\x1bOQ": curses.KEY_F2,
        b"\x1bOR": curses.KEY_F3, b"\x1bOS": curses.KEY_F4,
    }
    KEYS.update({b"\x1bO" + bytes([c]): key for c, key in
                 zip(b"ABCDHF", (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_RIGHT,
                                curses.KEY_LEFT, curses.KEY_HOME, curses.KEY_END))})
    KEYS.update({f"\x1b[{code}~".encode(): curses.KEY_F1 + index
                 for index, code in enumerate((15, 17, 18, 19, 20, 21, 23, 24), 4)})

    def __init__(self, pane):
        self.pane = pane
        self.overlay = os.environ["TMUX_PANE"]
        self.presented = False
        self.pending = b""

    def __enter__(self):
        self.fd = sys.stdin.fileno()
        self.settings = termios.tcgetattr(self.fd)
        self.resized = False
        self.resize_handler = signal.signal(signal.SIGWINCH, self.resize)
        # TCSANOW preserves characters typed while the helper was starting.
        tty.setraw(self.fd, termios.TCSANOW)
        return self

    def __exit__(self, *_):
        self.hide_cursor()
        termios.tcsetattr(self.fd, termios.TCSANOW, self.settings)
        signal.signal(signal.SIGWINCH, self.resize_handler)
        # Leave the last frame intact. Tmux reveals the original pane on exit.

    def resize(self, *_):
        self.resized = True

    def hide_cursor(self):
        sys.stdout.write("\x1b[?25l")
        sys.stdout.flush()

    def handoff_cursor(self, match):
        # Position the hidden overlay cursor at the destination before tmux
        # reveals the underlying copy cursor at the same location.
        sys.stdout.write(f"\x1b[?25l\x1b[{match.row + 1};{match.column + 1}H")
        sys.stdout.flush()

    def draw(self, snapshot, direction, hints=None, anchor=None, cursor=True):
        sys.stdout.write(render_frame(snapshot, direction, hints, anchor, cursor))
        sys.stdout.flush()
        if not self.presented:
            self.present(snapshot)

    def present(self, snapshot):
        # A cursor-position reply is a rendering barrier: tmux has consumed the
        # entire frame before replying. A flush alone only writes to the PTY.
        column = min(snapshot.cursor_x, snapshot.width - 1) + 1
        reply = f"\x1b[{snapshot.cursor_y + 1};{column}R".encode()
        sys.stdout.write("\x1b[6n")
        sys.stdout.flush()
        deadline = time.monotonic() + 2
        while reply not in self.pending:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.fd], [], [], remaining)[0]:
                raise OSError("timed out preparing overlay")
            data = os.read(self.fd, 4096)
            if not data:
                raise OSError("overlay input closed")
            self.pending += data
        self.pending = self.pending.replace(reply, b"", 1)

        metadata = tmux("display-message", "-p", "-t", self.pane,
                        STATE + " #{pane_left} #{pane_top}").strip()
        state, left, top = metadata.rsplit(" ", 2)
        if self.resized or state != snapshot.state:
            raise ValueError("pane changed; try again")
        tmux("move-pane", "-t", self.overlay, "-X", left, "-Y", top)
        self.presented = True

    def read(self, size):
        if self.pending:
            data, self.pending = self.pending[:size], self.pending[size:]
            return data
        return os.read(self.fd, size)

    def get_wch(self):
        while not self.resized:
            if not self.pending and not select.select([self.fd], [], [], 0.1)[0]:
                continue
            data = self.read(1)
            if not data:
                return "\x1b"
            if data == b"\x1b":
                while self.pending or select.select([self.fd], [], [], 0.01)[0]:
                    part = self.read(1)
                    if not part:
                        break
                    data += part
                    if data in self.KEYS:
                        return self.KEYS[data]
                    if not any(key.startswith(data) for key in self.KEYS):
                        break
                return "\x1b"
            length = 1
            if data[0] >= 0xF0:
                length = 4
            elif data[0] >= 0xE0:
                length = 3
            elif data[0] >= 0xC0:
                length = 2
            while len(data) < length:
                part = self.read(length - len(data))
                if not part:
                    return "\x1b"
                data += part
            return data.decode("utf-8", errors="replace")
        return curses.KEY_RESIZE


def read_key(screen):
    key = screen.get_wch()
    if key in ("\x1b", "\x03", "\x07", curses.KEY_RESIZE):
        return None
    return key


def tmux_key(key):
    special = {
        "\x00": "C-Space", "\t": "Tab", "\n": "Enter", "\r": "Enter", "\x7f": "BSpace",
        curses.KEY_BACKSPACE: "BSpace", curses.KEY_ENTER: "Enter",
        curses.KEY_UP: "Up", curses.KEY_DOWN: "Down",
        curses.KEY_LEFT: "Left", curses.KEY_RIGHT: "Right",
        curses.KEY_HOME: "Home", curses.KEY_END: "End",
        curses.KEY_PPAGE: "PPage", curses.KEY_NPAGE: "NPage",
        curses.KEY_DC: "DC", curses.KEY_IC: "IC",
    }
    if key in special:
        return special[key]
    if isinstance(key, str):
        return "C-" + chr(ord(key) + 64).lower() if 0 < ord(key) < 32 else key
    if curses.KEY_F1 <= key <= curses.KEY_F12:
        return "F" + str(key - curses.KEY_F1 + 1)
    return None


def interact(screen, pane, snapshot, direction):
    # Enter Flash as soon as f/F is pressed, before reading the search character.
    screen.draw(snapshot, direction)
    query = read_key(screen)
    if query is None:
        return None, None
    if not isinstance(query, str) or not query.isprintable():
        return None, tmux_key(query)
    anchor, hints = snapshot.find(query, direction)
    if anchor is None:
        return f"no matches for {query!r}", None
    screen.hide_cursor()
    message = jump(pane, snapshot, anchor)
    if message is None:
        screen.handoff_cursor(anchor)
    if message is not None or not hints:
        if message is None and snapshot.selection is not None:
            screen.draw(snapshot, direction, None, anchor, cursor=False)
        return message, None
    screen.draw(snapshot, direction, hints, anchor)
    while True:
        key = read_key(screen)
        if key is None:
            return None, None
        group = {label[1:]: match for label, match in hints.items()
                 if label[1:] and label[0] == key}
        if group:
            hints = group
            screen.draw(snapshot, direction, hints, anchor)
            continue
        if key in hints:
            screen.hide_cursor()
            message = jump(pane, snapshot, hints[key])
            if message is None:
                screen.handoff_cursor(hints[key])
                if snapshot.selection is not None:
                    screen.draw(snapshot, direction, None, hints[key], cursor=False)
            return message, None
        replay = tmux_key(key)
        if replay is not None:
            return None, replay


def jump(pane, snapshot, match):
    metadata = tmux("display-message", "-p", "-t", pane,
                    STATE + " #{copy_cursor_x} #{copy_cursor_y}").strip()
    state, column, row = metadata.rsplit(" ", 2)
    if state != snapshot.state:
        return "pane changed; try again"
    column, row = int(column), int(row)

    # Move directly from the current position instead of visiting top-left.
    # Native vertical motion stays on physical rows, including soft wraps.
    vertical = match.row - row
    if vertical:
        column = int(tmux(
            "send-keys", "-t", pane, "-N", abs(vertical), "-X",
            "cursor-down" if vertical > 0 else "cursor-up", ";",
            "display-message", "-p", "-t", pane, "#{copy_cursor_x}",
        ))

    # Vertical motion may follow the end of an empty line. Count actual glyphs
    # from that position: cursor-right skips wide-character padding cells.
    line_cells = list(cells(snapshot.lines[match.row]))
    step = sum(1 for x, _, _ in line_cells if x < column)
    line_width = sum(width for _, _, width in line_cells)
    step += max(0, column - line_width)
    distance = match.step - step
    if distance:
        tmux("send-keys", "-t", pane, "-N", abs(distance), "-X",
             "cursor-right" if distance > 0 else "cursor-left")
    return None


def main():
    if len(sys.argv) != 4 or sys.argv[3] not in ("forward", "backward"):
        print("Usage: flash.py PANE CLIENT forward|backward", file=sys.stderr)
        return 1
    pane, client, direction = sys.argv[1:]
    if not pane.startswith("%"):
        pane = "%" + pane
    message = None
    try:
        snapshot = Snapshot.capture(pane)
        with Terminal(pane) as screen:
            message, replay = interact(screen, pane, snapshot,
                                       1 if direction == "forward" else -1)
        if replay is not None:
            # The binding replays this key only after the overlay closes,
            # so keys such as y reach copy mode instead of the helper.
            tmux("set-option", "-p", "-t", pane, "@flash-replay-key", replay)
    except KeyboardInterrupt:
        return 0
    except subprocess.CalledProcessError as error:
        message = error.stderr.strip() or str(error)
    except (ValueError, curses.error, OSError) as error:
        message = str(error)
    if message:
        # Literal arguments, never interpolate captured terminal text into a
        # shell command. Escape # so a queried character cannot become a format.
        tmux("display-message", "-c", client, "Flash: " + message.replace("#", "##"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
