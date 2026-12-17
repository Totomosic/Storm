"""End-to-end checks for the Storm UCI executable (standard library only)."""

import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
import unittest


class Engine:
    def __init__(self, executable, cwd):
        self.process = subprocess.Popen(
            [executable], cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        self.pending = bytearray()

    def send(self, *commands):
        self.process.stdin.write(("".join(command + "\n" for command in commands)).encode())
        self.process.stdin.flush()

    def read_through(self, prefix, timeout=3):
        deadline = time.monotonic() + timeout
        lines = []
        while True:
            if b"\n" in self.pending:
                line, _, self.pending = self.pending.partition(b"\n")
                line = line.decode(errors="replace").rstrip()
                lines.append(line)
                if line.startswith(prefix):
                    return lines
                continue
            if not select.select([self.process.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                raise AssertionError(f"Timed out waiting for {prefix!r}: {lines[-4:]}")
            data = os.read(self.process.stdout.fileno(), 65536)
            if not data:
                raise AssertionError(f"Engine exited before sending {prefix!r}: {lines[-4:]}")
            self.pending.extend(data)

    def close(self):
        try:
            if self.process.poll() is None:
                self.send("quit")
                self.process.wait(timeout=2)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        finally:
            self.process.stdin.close()
            self.process.stdout.close()


class UciRegressions(unittest.TestCase):
    def setUp(self):
        # Use classical evaluation for deterministic, self-contained search tests.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.engine = Engine(EXECUTABLE, temp.name)
        self.addCleanup(self.engine.close)
        self.engine.send("uci", "isready")
        self.engine.read_through("uciok")
        self.engine.read_through("readyok")

    def search(self, *commands, timeout=3):
        self.engine.send(*commands)
        return self.engine.read_through("bestmove ", timeout=timeout)

    def test_terminal_with_clocks(self):
        for board in ("7k/6Q1/5K2/8/8/8/8/8", "7k/5Q2/5K2/8/8/8/8/8"):
            with self.subTest(board=board):
                lines = self.search(f"position fen {board} b - - 0 1", "go wtime 10000 btime 10000")
                self.assertEqual(lines[-1], "bestmove 0000")

    def test_immediate_stop_and_quit(self):
        for _ in range(10):
            lines = self.search("position startpos", "go infinite", "stop")
            self.assertRegex(lines[-1], r"^bestmove [a-h][1-8][a-h][1-8]")
        lines = self.search("go infinite", "quit")
        self.assertRegex(lines[-1], r"^bestmove [a-h][1-8][a-h][1-8]")
        self.assertEqual(self.engine.process.wait(timeout=3), 0)

    def test_short_movetime_and_no_clock_leak(self):
        self.assertRegex(self.search("go movetime 50", timeout=0.7)[-1], r"^bestmove [a-h][1-8]")
        self.search("go movetime 0")
        lines = self.search("go depth 4")
        self.assertTrue(any(line.startswith("info depth 4 ") for line in lines), lines)

    def test_mate_on_halfmove_100(self):
        for clock in (98, 99):
            with self.subTest(clock=clock):
                self.engine.send("ucinewgame")
                lines = self.search(f"position fen 7k/8/5KQ1/8/8/8/8/8 w - - {clock} 58", "go depth 3")
                self.assertEqual(lines[-1], "bestmove g6g7")
                self.assertTrue(any("score mate 1 " in line for line in lines), lines)

    def test_rule_50_still_draws_without_mate(self):
        lines = self.search("position fen 7k/8/8/8/8/8/1Q6/K7 w - - 99 58", "go depth 3")
        self.assertTrue(any("score cp 0 " in line for line in lines), lines)
        self.assertFalse(any("score mate " in line for line in lines), lines)

    def test_position_and_newgame_discard_old_history(self):
        old = "position fen 7k/8/5KQ1/8/8/8/8/8 w - - 0 53 moves g6h6 h8g8 h6g6 g8h8 g6g7"
        new = "position fen 7k/8/5K1Q/8/8/8/8/8 b - - 7 56 moves h8g8 h6g6 g8h8"
        for setup in ([], [old], [old, "ucinewgame"]):
            self.engine.send("ucinewgame")
            lines = self.search(*setup, new, "go depth 3")
            self.assertEqual(lines[-1], "bestmove g6g7")

    def test_nodes_respect_shared_limit(self):
        for threads in (1, 2):
            self.engine.send(f"setoption name Threads value {threads}")
            for count in (1, 17, 2050):
                with self.subTest(threads=threads, count=count):
                    lines = self.search("ucinewgame", "position startpos", f"go nodes {count}")
                    self.assertIn(f"info nodes {count}", lines)
                    self.assertRegex(lines[-1], r"^bestmove [a-h][1-8]")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: uci_regressions.py PATH_TO_STORM_CLI [unittest options]")
    EXECUTABLE = Path(sys.argv.pop(1)).resolve()
    unittest.main(verbosity=2)
