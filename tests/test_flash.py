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

    def test_dense_matches_are_limited_to_nearest_unique_labels(self):
        self.copy("a" * 135)
        self.tmux("send-keys", "-t", self.pane, "-X", "top-line", ";",
                  "send-keys", "-t", self.pane, "-X", "cursor-down", ";",
                  "send-keys", "-t", self.pane, "-N", 20, "-X", "cursor-right")
        snapshot = flash.Snapshot.capture(self.pane)
        self.assertEqual((snapshot.cursor_x, snapshot.cursor_y), (20, 1))
        self.assertEqual(len(snapshot.matches("a")), 135)
        for direction, expected in ((1, list(range(61, 84))),
                                    (-1, list(range(59, 36, -1)))):
            anchor, hints = snapshot.find("a", direction)
            self.assertEqual(len(hints), 22)
            self.assertFalse(set(hints) & set("ycdp"))
            targets = [anchor, *hints.values()]
            self.assertEqual([m.row * snapshot.width + m.column for m in targets], expected)
            for target in targets:
                self.assert_jump(snapshot, target)

    def test_dense_popup_jumps_after_one_label(self):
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
        self.tmux("set-option", "-g", "@test-popup-closed", 0)
        os.write(terminal, key.encode())
        output = self.wait_output(terminal, b"[2m")
        os.write(terminal, char.encode())
        return output

    def load_flash(self):
        self.tmux("run-shell", str(ROOT / "flash.tmux"))
        # Signal actual popup completion so the next test keystroke can't race
        # the helper's exit after it has moved the underlying copy cursor.
        for key in ("f", "F"):
            binding = shlex.split(self.tmux("list-keys", "-T", "copy-mode-vi", key))
            binding[-1] += " ; set-option -g @test-popup-closed 1"
            self.tmux(*binding)

    def test_real_popup_binding_and_cancellation(self):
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

    def test_popup_exit_keeps_content_visible(self):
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
               or self.state("#{@test-popup-closed}") != "1"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.fail(f"Cursor did not reach {expected}")
            if select.select([terminal], [], [], min(0.05, remaining))[0]:
                os.read(terminal, 65536)

    def test_popup_in_bottom_right_split(self):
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


if __name__ == "__main__":
    unittest.main()
