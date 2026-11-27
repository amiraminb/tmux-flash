"""Integration tests against a real, isolated tmux server."""

import fcntl
import os
from pathlib import Path
import pty
import re
import select
import shlex
import struct
import subprocess
import tempfile
import termios
import time
import unittest
from unittest.mock import patch

import flash


ROOT = Path(__file__).resolve().parents[1]


class LabelTests(unittest.TestCase):
    def test_two_key_labels_start_after_22_matches(self):
        for count, labelled, singles, prefixes in ((22, 22, 22, ""), (23, 23, 21, "m"),
                                                   (43, 43, 21, "m"), (44, 44, 20, "mn"),
                                                   (484, 484, 0, flash.LABELS[::-1]),
                                                   (500, 484, 0, flash.LABELS[::-1])):
            with self.subTest(count=count):
                labels = list(flash.assign_labels(list(range(count))))
                self.assertEqual(len(labels), labelled)
                self.assertEqual("".join(labels[:singles]), flash.LABELS[:singles])
                self.assertEqual("".join(dict.fromkeys(l[0] for l in labels[singles:])), prefixes)
                self.assertTrue(all(len(label) == 2 for label in labels[singles:]))


class StyleTests(unittest.TestCase):
    def test_mode_style_becomes_sgr(self):
        for style, sgr in (("fg=#112233,bg=#445566", "\x1b[38;2;17;34;51;48;2;68;85;102m"),
                           ("noattr,bg=themeyellow,fg=themeblack", "\x1b[43;30m"),
                           ("fg=colour141,bg=brightred,bold", "\x1b[38;5;141;101;1m"),
                           ("fg=default,bg=default", "\x1b[39;49m"),
                           ("noattr", "\x1b[7m")):
            with self.subTest(style=style):
                self.assertEqual(flash.style_sgr(style), sgr)

    def test_selection_shapes(self):
        sgr = flash.style_sgr("reverse")
        char = flash.Selection("char", (1, 5), (3, 2), True, sgr)
        self.assertEqual([char.contains(row, column, (3, 2)) for row, column in
                          ((1, 4), (1, 5), (2, 0), (2, 39), (3, 2), (3, 3))],
                         [False, True, True, True, True, False])
        self.assertTrue(char.contains(1, 4, (0, 0)) and not char.contains(1, 6, (0, 0)))
        line = flash.Selection("line", (4, 0), (4, 0), True, sgr)
        self.assertEqual([line.contains(row, 7, (2, 3)) for row in range(1, 6)],
                         [False, True, True, True, False])
        rectangle = flash.Selection("rectangle", (1, 4), (2, 6), True, sgr)
        self.assertEqual([rectangle.contains(row, column, (3, 2)) for row, column in
                          ((1, 1), (1, 3), (2, 5), (2, 4), (3, 2), (4, 3))],
                         [False, True, False, True, True, False])
        frozen = flash.Selection("char", (0, 1), (0, 4), False, sgr)
        self.assertEqual([frozen.contains(0, column, (9, 9)) for column in range(0, 7)],
                         [False, True, True, True, True, False, False])

    def test_selection_parse_reads_tmux_formats(self):
        text = "1 1 char 0 0 40 17 37 31 fg=#112233,bg=#445566"
        selection = flash.Selection.parse(text, (6, 17))
        self.assertEqual((selection.mode, selection.start, selection.end, selection.follows),
                         ("char", (9, 0), (6, 17), True))
        self.assertIsNone(flash.Selection.parse("0 0 char 0     31 fg=red", (6, 17)))
        self.assertIsNone(flash.Selection.parse("1 1 char 0 x 1 2 3 31 fg=red", (6, 17)))
        self.assertIsNone(flash.Selection.parse("1 1 char 0     31 fg=red", (6, 17)))
        line = flash.Selection.parse("1 1 line 0 0 38 0 40 31 fg=red", (7, 0))
        self.assertEqual((line.mode, line.start), ("line", (9, 0)))
        rectangle = flash.Selection.parse("0 1 char 1 17 37 17 37 31 fg=red", (6, 17))
        self.assertEqual(rectangle.mode, "rectangle")


class FlashTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="flash-")
        self.addCleanup(self.directory.cleanup)
        self.socket = str(Path(self.directory.name) / "s")
        old = self.tmux("-f", "/dev/null", "new-session", "-d", "-s", "test",
                        "-x", 40, "-y", 10, "-P", "-F", "#{pane_id}", "cat").strip()
        self.addCleanup(self.stop_server)
        self.pane = self.tmux("split-window", "-E", "-P", "-F", "#{pane_id}",
                              "-t", old).strip()
        self.tmux("kill-pane", "-t", old)
        self.tmux("set-option", "-g", "mode-keys", "vi")
        self.tmux("set-option", "-g", "status", "off")
        self.tmux("set-option", "-g", "window-size", "manual")
        self.mock = patch.object(flash, "tmux", self.tmux)
        self.mock.start()
        self.addCleanup(self.mock.stop)

    def tmux(self, *args, data=None):
        result = subprocess.run(
            ["tmux", "-S", self.socket, *map(str, args)], input=data, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5,
        )
        if result.returncode:
            self.fail(result.stderr)
        return result.stdout

    def stop_server(self):
        subprocess.run(["tmux", "-S", self.socket, "kill-server"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def output(self, text):
        self.tmux("display-message", "-I", "-t", self.pane, data=text)

    def copy(self, text):
        self.output(text)
        self.tmux("copy-mode", "-t", self.pane)
        return flash.Snapshot.capture(self.pane)

    def state(self, fmt):
        return self.tmux("display-message", "-p", "-t", self.pane, fmt).strip()

    def assert_jump(self, snapshot, match):
        self.assertIsNone(flash.jump(self.pane, snapshot, match))
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"),
                         f"{match.column},{match.row}")
        self.assertEqual(self.state(flash.STATE), snapshot.state)

    def test_positions_with_blank_wrapped_and_unicode_lines(self):
        snapshot = self.copy("first alpha\r\n\r\nthird apple\r\n界 e\u0301 apple\r\n"
                             + "x" * 45 + " apple\r\nlast\r\n")
        matches = snapshot.matches("a")
        self.assertEqual([(m.row, m.column) for m in matches],
                         [(0, 6), (0, 10), (2, 6), (3, 5), (5, 6), (6, 1)])
        for match in matches:
            with self.subTest(match=match):
                self.assert_jump(snapshot, match)

    def test_scrollback_uses_frozen_visible_text(self):
        self.copy("".join(f"line {i:02} apple\r\n" for i in range(35)))
        self.tmux("send-keys", "-t", self.pane, "-N", 8, "-X", "scroll-up")
        snapshot = flash.Snapshot.capture(self.pane)
        self.assertIn("line 18 apple", snapshot.lines[0])
        self.output("new output apple\r\n" * 20)
        self.assertEqual(flash.Snapshot.capture(self.pane).lines, snapshot.lines)
        self.assert_jump(snapshot, snapshot.matches("a")[3])

    def test_selection_anchor_is_preserved(self):
        snapshot = self.copy("alpha one\r\n\r\nbravo two\r\ncharlie three\r\n")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-N", 2, "-X", "cursor-right", ";",
                  "send-keys", "-t", self.pane, "-X", "begin-selection")
        anchor = self.state("#{selection_start_x},#{selection_start_y}")
        self.assert_jump(snapshot, snapshot.matches("t")[-1])
        self.assertEqual(self.state("#{selection_start_x},#{selection_start_y}"), anchor)
        self.tmux("send-keys", "-t", self.pane, "-X", "copy-selection-no-clear")
        self.assertEqual(self.tmux("show-buffer"), "pha one\n\nbravo two\ncharlie t")

    def test_dense_matches_get_nearest_single_then_double_labels(self):
        self.copy("a" * 135)
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-X", "cursor-down", ";",
                  "send-keys", "-t", self.pane, "-N", 20, "-X", "cursor-right")
        snapshot = flash.Snapshot.capture(self.pane)
        self.assertEqual((snapshot.cursor_x, snapshot.cursor_y), (20, 1))
        self.assertEqual(len(snapshot.matches("a")), 135)
        for direction, expected, singles in ((1, list(range(61, 135)), 19),
                                             (-1, list(range(59, -1, -1)), 20)):
            anchor, hints = snapshot.find("a", direction)
            self.assertFalse(set("".join(hints)) & set("ycdp"))
            self.assertEqual("".join(hints)[:singles], flash.LABELS[:singles])
            self.assertTrue(all(len(label) == 2 for label in list(hints)[singles:]))
            targets = [anchor, *hints.values()]
            self.assertEqual([m.row * snapshot.width + m.column for m in targets], expected)
            for target in targets[::9]:
                self.assert_jump(snapshot, target)

    def test_double_labels_hide_second_key_on_a_target_or_the_edge(self):
        self.copy("x\r\n" + "a " * 19 + "a\r\n" + "a " * 19 + "a\r\n" + "a" * 40)
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        snapshot = flash.Snapshot.capture(self.pane)
        anchor, hints = snapshot.find("a", 1)
        self.output(flash.render_frame(snapshot, 1, hints, anchor))
        self.assertEqual(self.tmux("capture-pane", "-p", "-t", self.pane).splitlines()[1:4],
                         ["a " + " ".join(flash.LABELS[:19]),
                          "".join("m" + key for key in flash.LABELS[:20]),
                          "mm" + "n" * 22 + "b" * 16])

    def test_dense_overlay_jumps_after_one_label(self):
        self.copy("a" * 135 + "\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), "1,0")
        os.write(terminal, b"a")
        self.wait_cursor(terminal, "2,0")

    def test_dense_overlay_jumps_after_two_label_keys(self):
        self.copy("a" * 135 + "\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[36m")
        os.write(terminal, b"n")
        self.wait_output(terminal, b"[35m")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), "1,0")
        os.write(terminal, b"s")
        self.wait_cursor(terminal, "1,1")

    def test_flash_dimming_is_directional_before_query(self):
        self.copy("\x1b[31mbefore\r\nleft X right\r\nafter\x1b[0m")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-X", "cursor-down", ";",
                  "send-keys", "-t", self.pane, "-N", 5, "-X", "cursor-right")
        snapshot = flash.Snapshot.capture(self.pane)
        for direction in (1, -1):
            frame = flash.render_frame(snapshot, direction)
            self.assertNotIn("\x1b[2J", frame)
            self.assertNotIn("?1049", frame)
            self.assertTrue(frame.startswith("\x1b[?2026h"))
            self.assertTrue(frame.endswith("\x1b[?2026l"))
            self.output(frame)
            grid = self.tmux("capture-pane", "-p", "-R", "-t", self.pane)
            for row, column, dimmed in ((0, 0, direction < 0), (1, 0, direction < 0),
                                        (1, 5, False), (1, 7, direction > 0),
                                        (2, 0, direction > 0)):
                cell = next(line for line in grid.splitlines() if f"C {row},{column} " in line)
                self.assertEqual("attr=DIM" in cell, dimmed)
                self.assertIn("fg=red[1]", cell)

    def test_repaint_restores_labels_without_clearing(self):
        self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        snapshot = flash.Snapshot.capture(self.pane)
        anchor, hints = snapshot.find("a", 1)
        self.output(flash.render_frame(snapshot, 1, hints, anchor))
        labelled = self.tmux("capture-pane", "-p", "-t", self.pane)
        self.assertIn("second spple", labelled)
        self.output(flash.render_frame(snapshot, 1))
        self.assertEqual(self.tmux("capture-pane", "-p", "-t", self.pane).splitlines()[:3],
                         ["first alpha", "second apple", "ready"])

    def cell(self, row, column, pane=None):
        grid = self.tmux("capture-pane", "-p", "-R", "-t", pane or self.pane)
        return next(line for line in grid.splitlines() if f"C {row},{column} " in line)

    def select(self, text, columns, rows=0):
        self.copy(text)
        self.tmux("set-option", "-wg", "mode-style", "fg=#112233,bg=#445566")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-N", 2, "-X", "cursor-right", ";",
                  "send-keys", "-t", self.pane, "-X", "begin-selection", ";",
                  "send-keys", "-t", self.pane, "-N", columns, "-X", "cursor-right")
        if rows:
            self.tmux("send-keys", "-t", self.pane, "-N", rows, "-X", "cursor-down")
        return flash.Snapshot.capture(self.pane)

    def test_selection_is_painted_while_flash_waits_for_a_character(self):
        snapshot = self.select("alpha beta gamma\r\nsecond line", 5)
        self.assertEqual(snapshot.selection.follows, True)
        self.output(flash.render_frame(snapshot, 1))
        for column, painted in ((1, False), (2, True), (5, True), (7, True), (8, False)):
            with self.subTest(column=column):
                self.assertEqual("bg=#445566" in self.cell(0, column), painted)

    def test_selection_extends_to_the_first_match(self):
        snapshot = self.select("alpha beta gamma\r\nsecond line", 1)
        anchor, hints = snapshot.find("a", 1)
        self.assertEqual((anchor.row, anchor.column), (0, 4))
        self.output(flash.render_frame(snapshot, 1, hints, anchor))
        for column, painted in ((2, True), (4, True), (5, False), (9, False)):
            with self.subTest(column=column):
                self.assertEqual("bg=#445566" in self.cell(0, column), painted)

    def test_selection_spans_rows_up_to_the_match(self):
        snapshot = self.select("alpha beta gamma\r\nsecond apple pie", 1, rows=1)
        anchor, _ = snapshot.find("p", 1)
        self.assertEqual((anchor.row, anchor.column), (1, 8))
        self.output(flash.render_frame(snapshot, 1, None, anchor))
        for row, column, painted in ((0, 1, False), (0, 2, True), (0, 39, True),
                                     (1, 0, True), (1, 8, True), (1, 9, False)):
            with self.subTest(row=row, column=column):
                self.assertEqual("bg=#445566" in self.cell(row, column), painted)

    def test_selection_follows_a_backward_jump(self):
        snapshot = self.select("alpha beta gamma", 8)
        anchor, _ = snapshot.find("a", -1)
        self.assertEqual((anchor.row, anchor.column), (0, 9))
        self.output(flash.render_frame(snapshot, -1, None, anchor))
        for column, painted in ((1, False), (2, True), (9, True), (10, False)):
            with self.subTest(column=column):
                self.assertEqual("bg=#445566" in self.cell(0, column), painted)

    def test_frame_without_a_selection_is_unchanged(self):
        snapshot = self.copy("alpha beta\r\n")
        self.assertIsNone(snapshot.selection)
        self.output(flash.render_frame(snapshot, 1))
        self.assertNotIn("bg=#445566", self.cell(0, 3))

    def test_dimming_is_kept_outside_the_selection(self):
        snapshot = self.select("alpha beta gamma\r\nsecond line", 1)
        self.output(flash.render_frame(snapshot, 1))
        self.assertNotIn("attr=DIM", self.cell(0, 3))
        self.assertIn("attr=DIM", self.cell(0, 12))

    def test_resize_aborts_without_moving(self):
        snapshot = self.copy("alpha beta\r\n")
        self.tmux("resize-window", "-x", 50, "-y", 10)
        before = self.state("#{copy_cursor_x},#{copy_cursor_y}")
        self.assertEqual(flash.jump(self.pane, snapshot, snapshot.matches("a")[0]),
                         "pane changed; try again")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), before)

    def attach(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 10, 40, 0, 0))
        env = dict(os.environ, TERM="xterm-256color", TMUX="")
        client = subprocess.Popen(["tmux", "-S", self.socket, "attach-session", "-t", "test"],
                                  stdin=slave, stdout=slave, stderr=slave,
                                  env=env, start_new_session=True)
        os.close(slave)
        self.addCleanup(os.close, master)
        self.addCleanup(self.close_client, client)
        return master

    @staticmethod
    def close_client(client):
        client.terminate()
        try:
            client.wait(timeout=1)
        except subprocess.TimeoutExpired:
            client.kill()
            client.wait(timeout=5)

    def wait_output(self, fd, needle):
        output = b""
        deadline = time.monotonic() + 5
        while needle not in output:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
                self.fail(f"Missing terminal output {needle!r}: {output!r}")
            output += os.read(fd, 65536)
        return output

    def find(self, terminal, char, key="f"):
        self.tmux("set-option", "-g", "@test-overlay-closed", 0)
        os.write(terminal, key.encode())
        output = self.wait_output(terminal, b"[2m")
        os.write(terminal, char.encode())
        return output

    def load_flash(self):
        self.tmux("run-shell", str(ROOT / "flash.tmux"))
        # Signal actual overlay completion so the next test keystroke can't race
        # the helper's exit after it has moved the underlying copy cursor.
        for key in ("f", "F"):
            binding = shlex.split(self.tmux("list-keys", "-T", "copy-mode-vi", key))
            binding[-1] += " ; set-option -g @test-overlay-closed 1"
            self.tmux(*binding)

    def test_real_overlay_binding_and_cancellation(self):
        snapshot = self.copy("first alpha\r\nsecond apple\r\nready\r\n")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), "6,0")
        os.write(terminal, b"a")
        self.wait_cursor(terminal, "10,0")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), "10,0")
        self.assertEqual(self.state(flash.STATE), snapshot.state)

        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), "7,1")
        os.write(terminal, b"\x1b")
        self.wait_cursor(terminal, "7,1")

    def test_real_overlay_shows_the_selection_while_hints_wait(self):
        self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("set-option", "-wg", "mode-style", "fg=#112233,bg=#445566")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-N", 2, "-X", "cursor-right", ";",
                  "send-keys", "-t", self.pane, "-X", "begin-selection")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        overlay = next(pane for pane in self.tmux("list-panes", "-F", "#{pane_id}").split()
                       if pane != self.pane)
        for column, painted in ((1, False), (2, True), (5, True), (6, True), (7, False)):
            with self.subTest(column=column):
                self.assertEqual("bg=#445566" in self.cell(0, column, overlay), painted)
        os.write(terminal, b"\x1b")
        self.wait_cursor(terminal, "6,0")

    def test_overlay_exit_keeps_content_visible(self):
        self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        os.write(terminal, b"\x1b")
        closing = self.wait_output(terminal, b"first alpha")
        # The old curses teardown switched to an empty screen and cleared the
        # first row before tmux restored this nonempty pane.
        self.assertIsNone(re.search(rb"\x1b\[(?:H|1;1H)(?:\x1b\[[0-9;:]*m)*\x1b\[K", closing))
        self.wait_cursor(terminal, "6,0")

    def test_cursor_is_positioned_before_becoming_visible_on_exit(self):
        self.tmux("set-option", "-as", "terminal-features", ",xterm-256color:sync")
        self.copy("alpha beta alpha\r\nsecond apple\r\nthird apricot\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-X", "cursor-down", ";",
                  "send-keys", "-t", self.pane, "-N", 3, "-X", "cursor-right")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        os.write(terminal, b"a")
        closing = self.wait_output(terminal, b"third apricot")
        if b"\x1b[?25h" not in closing:
            closing += self.wait_output(terminal, b"\x1b[?25h")
        first_show = closing.index(b"\x1b[?25h")
        self.assertIn(b"\x1b[3;7H", closing[:first_show])
        self.wait_cursor(terminal, "6,2")

    def test_backward_jump_and_forward_skip_current_character(self):
        self.copy("alpha beta alpha beta\r\nready")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "b", key="F")
        self.wait_output(terminal, b"[35m")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), "17,0")
        os.write(terminal, b"a")
        self.wait_cursor(terminal, "6,0")
        self.find(terminal, "b")
        self.wait_cursor(terminal, "17,0")

    def test_excluded_key_runs_copy_action_after_auto_jump(self):
        self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-X", "begin-selection")
        self.tmux("bind-key", "-T", "copy-mode-vi", "y",
                  "send-keys", "-X", "copy-selection-no-clear")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        os.write(terminal, b"y")
        self.wait_cursor(terminal, "6,0")
        self.assertEqual(self.tmux("show-buffer"), "first a")
        self.assertEqual(self.state("#{@flash-replay-key}"), "")

    def test_arrow_key_is_forwarded_after_hints(self):
        self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        os.write(terminal, b"\x1b[C")
        self.wait_cursor(terminal, "7,0")

    def test_single_match_and_no_match(self):
        self.copy("alpha beta\r\nunique Z\r\nready\r\n")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "Z")
        self.wait_cursor(terminal, "7,1")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), "7,1")

        self.find(terminal, "~")
        self.wait_output(terminal, b"no matches")
        self.assertEqual(self.state("#{copy_cursor_x},#{copy_cursor_y}"), "7,1")

    def test_literal_punctuation_queries(self):
        snapshot = self.copy("x ' \" \\ # $ ; ~ 界\r\nready\r\n")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        for query in "'\"\\#$;~界":
            with self.subTest(query=query):
                target = snapshot.matches(query)[0]
                self.find(terminal, query)
                self.wait_cursor(terminal, f"{target.column},{target.row}")

    def wait_cursor(self, terminal, expected):
        deadline = time.monotonic() + 5
        while (self.state("#{copy_cursor_x},#{copy_cursor_y}") != expected
               or self.state("#{@test-overlay-closed}") != "1"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.fail(f"Cursor did not reach {expected}")
            if select.select([terminal], [], [], min(0.05, remaining))[0]:
                os.read(terminal, 65536)

    def test_overlay_in_bottom_right_split(self):
        self.pane = self.tmux("split-window", "-h", "-E", "-P", "-F", "#{pane_id}").strip()
        self.pane = self.tmux("split-window", "-v", "-E", "-P", "-F", "#{pane_id}").strip()
        self.copy("one alpha\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        top, left = map(int, self.state("#{pane_top},#{pane_left}").split(","))
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        output = self.find(terminal, "a")
        output += self.wait_output(terminal, b"[35m")
        self.assertRegex(output, f"\x1b\\[(?:{top + 1}|{top + 2});{left + 1}H".encode())
        os.write(terminal, b"\x03")
        self.wait_output(terminal, b"one alpha")

    def finish_frame(self, terminal, output):
        if output.rfind(b"\x1b[?2026h") > output.rfind(b"\x1b[?2026l"):
            output += self.wait_output(terminal, b"\x1b[?2026l")
        return output

    def test_entry_and_cancellation_have_no_blank_frame_or_cursor_detour(self):
        self.tmux("set-option", "-as", "terminal-features", ",xterm-256color:sync")
        self.tmux("set-option", "-w", "window-style", "bg=red")
        self.tmux("set-option", "-w", "window-active-style", "bg=blue")
        self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-X", "cursor-down", ";",
                  "send-keys", "-t", self.pane, "-N", 3, "-X", "cursor-right")
        self.load_flash()
        terminal = self.attach()
        initial = self.finish_frame(terminal, self.wait_output(terminal, b"ready"))
        self.tmux("set-option", "-g", "@test-overlay-closed", 0)
        os.write(terminal, b"f")
        opening = self.finish_frame(terminal, self.wait_output(terminal, b"[2m"))
        os.write(terminal, b"\x03")
        closing = self.finish_frame(terminal, self.wait_output(terminal, b"first alpha"))
        self.wait_cursor(terminal, "3,1")

        # Replay every terminal-visible synchronized frame into a real terminal
        # grid. Checking only the final copy cursor misses the startup glitch.
        recorder = self.tmux("new-window", "-d", "-E", "-P", "-F", "#{pane_id}").strip()
        self.tmux("display-message", "-I", "-t", recorder, data=initial.decode())
        for phase, output in (("opening", opening), ("closing", closing)):
            frames = output.split(b"\x1b[?2026l")
            self.assertGreater(len(frames), 1)
            for index, frame in enumerate(frames[:-1]):
                with self.subTest(phase=phase, frame=index):
                    self.tmux("display-message", "-I", "-t", recorder,
                              data=(frame + b"\x1b[?2026l").decode())
                    lines = self.tmux("capture-pane", "-p", "-t", recorder).splitlines()
                    self.assertTrue(lines[0].startswith("first alpha"))
                    self.assertTrue(lines[1].startswith("second apple"))
                    grid = self.tmux("capture-pane", "-p", "-R", "-t", recorder)
                    cell = next(line for line in grid.splitlines() if "C 0,0 " in line)
                    self.assertIn("bg=blue[4]", cell)
                    cursor = self.tmux("display-message", "-p", "-t", recorder,
                                       "#{cursor_flag} #{cursor_x},#{cursor_y}").strip()
                    if cursor.startswith("1 "):
                        self.assertEqual(cursor, "1 3,1")
        for option in ("window-style", "pane-border-style"):
            self.assertEqual(self.tmux("show-option", "-pq", "-t", self.pane, option), "")

    def test_local_styles_and_window_name_format_are_restored(self):
        self.tmux("set-option", "-p", "-t", self.pane, "window-style", "")
        self.tmux("set-option", "-p", "-t", self.pane, "pane-border-style", "fg=green")
        self.tmux("set-option", "-w", "automatic-rename-format", "#{?pane_in_mode,COPY,OTHER}")
        title = "Amir's #{pane_id}"
        self.output(f"\x1b]2;{title}\x07")
        self.copy("first alpha\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        before = self.tmux("show-options", "-p", "-t", self.pane)
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        self.assertEqual(self.state("#{E:automatic-rename-format}"), "COPY")
        overlay = self.state("#{window_modal_pane}")
        self.assertEqual(self.tmux("display-message", "-p", "-t", overlay,
                                   "#{pane_title}").strip(), title)
        os.write(terminal, b"\x1b")
        self.wait_cursor(terminal, "6,0")
        self.assertEqual(self.tmux("show-options", "-p", "-t", self.pane), before)
        self.assertEqual(self.state("#{automatic-rename-format}"), "#{?pane_in_mode,COPY,OTHER}")

    def test_typeahead_is_kept_while_the_first_frame_is_preparing(self):
        self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        wrapper = Path(self.directory.name) / "slow-start.sh"
        wrapper.write_text("#!/bin/sh\ntmux wait-for test-release-startup\n"
                           f"exec sh {shlex.quote(str(ROOT / 'overlay.sh'))} \"$@\"\n")
        binding = shlex.split(self.tmux("list-keys", "-T", "copy-mode-vi", "f"))
        binding[-1] = binding[-1].replace(str(ROOT / "overlay.sh"), str(wrapper))
        self.tmux(*binding)
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.tmux("set-option", "-g", "@test-overlay-closed", 0)
        os.write(terminal, b"f")
        deadline = time.monotonic() + 5
        while not self.state("#{window_modal_pane}"):
            if time.monotonic() > deadline:
                self.fail("Overlay did not start")
            if select.select([terminal], [], [], 0.01)[0]:
                os.read(terminal, 65536)
        os.write(terminal, b"aa")
        self.tmux("wait-for", "-S", "test-release-startup")
        self.wait_cursor(terminal, "10,0")

    def test_overlay_preserves_a_zoomed_pane(self):
        self.tmux("split-window", "-h", "-d", "-E", "-t", self.pane)
        self.tmux("resize-pane", "-Z", "-t", self.pane)
        snapshot = self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        os.write(terminal, b"a")
        self.wait_cursor(terminal, "10,0")
        self.assertEqual(self.state("#{window_zoomed_flag}"), "1")
        self.assertEqual(self.state(flash.STATE), snapshot.state)
        self.assertEqual(self.state("#{window_modal_pane}"), "")

    def test_resizing_an_open_overlay_cleans_up(self):
        self.copy("first alpha\r\nsecond apple\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.find(terminal, "a")
        self.wait_output(terminal, b"[35m")
        self.tmux("resize-window", "-x", 30, "-y", 8)
        self.wait_cursor(terminal, "6,0")
        self.assertEqual(self.state("#{window_modal_pane}"), "")
        self.assertNotIn("@flash-", self.tmux("show-options", "-p", "-t", self.pane))

    def test_failed_overlay_creation_restores_options(self):
        self.pane = self.tmux("new-pane", "-O", "-B", "none", "-E", "-P",
                              "-x", 40, "-y", 10, "-X", 0, "-Y", 0,
                              "-F", "#{pane_id}").strip()
        self.copy("first alpha\r\nready")
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line")
        before = self.tmux("show-options", "-p", "-t", self.pane)
        rename = self.tmux("show-option", "-wq", "-t", self.pane, "automatic-rename-format")
        self.load_flash()
        terminal = self.attach()
        self.wait_output(terminal, b"ready")
        self.tmux("set-option", "-g", "@test-overlay-closed", 0)
        os.write(terminal, b"f")
        self.wait_output(terminal, b"already has a modal pane")
        self.wait_cursor(terminal, "0,0")
        self.assertEqual(self.tmux("show-options", "-p", "-t", self.pane), before)
        self.assertEqual(self.tmux("show-option", "-wq", "-t", self.pane,
                                   "automatic-rename-format"), rename)


if __name__ == "__main__":
    unittest.main()
