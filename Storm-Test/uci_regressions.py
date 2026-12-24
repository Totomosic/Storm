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

    def test_multipv_above_twenty_matches_advertised_range_and_legal_moves(self):
        fen = "2rqkb1r/pp2pppp/2bp1n2/6B1/4P3/2N5/PPPQ1PPP/R3KB1R w KQk - 0 9"
        # Eight legal promoted queens produce 135 available moves, so the
        # advertised upper bound can be tested rather than just read back.
        many = "6Q1/8/2Q5/8/Q2QK2k/1Q3Q2/6Q1/1Q6 w - - 0 1"
        self.engine.send("uci")
        self.assertIn("option name MultiPV type spin default 1 min 1 max 100", self.engine.read_through("uciok"))
        for setting, position, depth, expected in ((25, "fen " + fen, 2, 25), (100, "fen " + fen, 2, 43),
                                                    (100, "startpos", 2, 20), (100, "fen " + many, 1, 100),
                                                    (999, "fen " + many, 1, 100)):
            with self.subTest(setting=setting, position=position):
                lines = self.search("ucinewgame", f"setoption name MultiPV value {setting}",
                                    "position " + position, f"go depth {depth}")
                lines = [line.split() for line in lines if line.startswith(f"info depth {depth} ")]
                ranks = [int(line[line.index("multipv") + 1]) for line in lines]
                self.assertEqual(ranks, list(range(1, expected + 1)))
                self.assertEqual(len({line[line.index("pv") + 1] for line in lines}), expected)

    def test_multipv_never_promotes_a_provisional_aspiration_line(self):
        # At depth five, rank three fails low, then high. An intermediate
        # f2f3 was incorrectly promoted over a completed line during final sort.
        moves = "g1f3 g8f6 g2g3 d7d5 f1g2 c7c6 e1g1 c8f5 d2d3 e7e6 b1d2 f8e7 f3h4 f5g4 d1e1 c6c5"
        lines = self.search("setoption name MultiPV value 3", "position startpos moves " + moves, "go depth 5")
        rows = [line.split() for line in lines if line.startswith("info depth ") and " multipv " in line]
        # Fresh provisional moves have no completed SearchedDepth. Every row
        # must carry this iteration's completion marker, not merely a sorted score.
        self.assertEqual([(int(r[r.index("depth") + 1]), int(r[r.index("multipv") + 1])) for r in rows],
                         [(depth, rank) for depth in range(1, 6) for rank in range(1, 4)])
        for r in rows:
            self.assertNotIn("lowerbound", r)
            self.assertNotIn("upperbound", r)
            self.assertGreaterEqual(int(r[r.index("seldepth") + 1]), len(r[r.index("pv") + 1:]))

    def test_selective_depth_includes_quiescence(self):
        # A depth-one castle enters a forcing capture chain. Selective depth is
        # how far the engine actually looked, not just the full-search horizon.
        fen = "2rqkb1r/pp2pppp/2bp1n2/6B1/4P3/2N5/PPPQ1PPP/R3KB1R w KQk - 0 9"
        lines = self.search("position fen " + fen, "go depth 1 searchmoves e1c1")
        info = next(line.split() for line in lines if line.startswith("info depth 1 "))
        length = len(info) - 1 - info.index("pv")
        self.assertGreaterEqual(length, 3)
        self.assertGreaterEqual(int(info[info.index("seldepth") + 1]), length)

    def test_promotion_phase_interpolates_without_extrapolating(self):
        line = "position startpos moves a2a4 h7h5 a4a5 h5h4 a5a6 h4h3 a6b7 h3g2"
        # Both pawns can capture an unmoved rook and promote. A minor instead
        # of a rook loses seven phase units; an extra queen must saturate MG.
        mirrored_queen = "rnbqkbnr/1pppppPp/8/8/8/8/P1PPPPP1/qNBQKBNR w Kkq - 0 5"
        for position, expected, tempo in [(line, 0, 10), (line + " b7a8n", 7, -10), (line + " b7a8q", 0, -10),
                                          (line + " b7a8q g2h1q", 0, 10), ("position fen " + mirrored_queen, 0, 10)]:
            with self.subTest(position=position):
                self.engine.send(position, "eval", "isready")
                out = self.engine.read_through("readyok")
                phase = next(row for row in out if row.startswith("Game stage:"))
                self.assertEqual(int(phase.split()[2]), expected)
                if expected == 0:
                    # FormatEvaluation reports White POV including tempo for the side to move.
                    mg = int(next(row for row in out if "Total |" in row).split("|")[-1].split()[0])
                    actual = int(next(row for row in out if row.startswith("Total evaluation:")).split()[2])
                    self.assertEqual(actual, int((mg + tempo) * 3 / 4))

    def test_classical_eval_white_pov_credits_tempo_to_the_mover(self):
        start = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR"
        for side, expected in (("w", 7), ("b", -7)):
            self.engine.send("position fen " + start + " " + side + " KQkq - 0 1", "eval")
            line = self.engine.read_through("Total evaluation: ")[-1]
            self.assertEqual(line, f"Total evaluation: {expected} (white side)")

    def test_promoted_attack_static_score_does_not_wrap_or_encode_mate(self):
        # Both versions of this composed position have a legal king escape.
        # The attacking-side advantage exceeds 32767 before CP scaling.
        for fen, expected in (
            ("8/1RB5/N1Q2N2/R5R1/3k3Q/N4K1B/8/B6Q b - - 0 1", 19899),
            ("b6q/8/n4k1b/3K3q/r5r1/n1q2n2/1rb5/8 w - - 0 1", -19899),
        ):
            with self.subTest(fen=fen):
                self.engine.send("position fen " + fen, "eval")
                line = self.engine.read_through("Total evaluation: ")[-1]
                self.assertEqual(line, f"Total evaluation: {expected} (white side)")

    def test_promoted_attack_cannot_report_mate_for_bare_king(self):
        # Black's only move is Kf4; White then has multiple legal mates.
        # An overflowing quiet estimate previously printed "score mate 161"
        # at depth 2, which is impossible for Black's bare king.
        lines = self.search("position fen 1RN1N3/B7/5BR1/8/4k1BR/1QQ5/8/3K2Q1 b - - 0 1", "go depth 2")
        depth2 = next(row.split() for row in lines if row.startswith("info depth 2 "))
        score = depth2.index("score")
        self.assertEqual(depth2[score + 1:score + 3], ["mate", "-1"])
        self.assertEqual(lines[-1].split()[1], "e4f4")

    def test_queen_knight_conversion_rewards_separation_only_in_the_four_piece_ending(self):
        def king_endgame_term(board, colour):
            self.engine.send(f"position fen {board} {colour} - - 0 1", "eval", "isready")
            term = next(row for row in self.engine.read_through("readyok") if "King Safety |" in row)
            return int(term.split("|")[1 if colour == "w" else 2].split()[1])

        # Both knights have three safe destinations, but the first is much
        # further from its king. This is a guidance score, not adjudication.
        for colour, far, near in (
                ("w", "7k/n7/8/8/5Q2/8/1K6/8", "7k/6n1/8/8/5Q2/8/1K6/8"),
                ("b", "8/1k6/8/5q2/8/8/N7/7K", "8/1k6/8/5q2/8/8/6N1/7K")):
            self.assertEqual(king_endgame_term(far, colour) - king_endgame_term(near, colour), 60)

        # A fifth piece disables this material-specific guidance.
        far = "7k/n7/8/8/5Q2/3P4/1K6/8"
        near = "7k/6n1/8/8/5Q2/3P4/1K6/8"
        self.assertEqual(king_endgame_term(far, "w"), king_endgame_term(near, "w"))

    def test_classical_only_uci_ignores_legacy_network_option_and_file(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        (Path(temp.name) / "legacy.nnue").write_text("legacy engine file; do not open\n")
        engine = Engine(EXECUTABLE, temp.name)
        self.addCleanup(engine.close)
        engine.send("uci")
        intro = engine.read_through("uciok")
        self.assertFalse(any("nnue" in line.lower() for line in intro), intro)

        def completed_search():
            engine.send("ucinewgame", "position startpos", "go depth 6")
            lines = engine.read_through("bestmove ")
            depth = next(line for line in reversed(lines) if line.startswith("info depth "))
            # Timing/NPS are volatile: compare the score and principal variation.
            fields = depth.split()
            score = fields.index("score")
            pv = fields.index("pv")
            return fields[score + 1:score + 3], fields[pv + 1:], lines[-1]

        baseline = completed_search()
        engine.send("setoption name Use NNUE value true", "isready")
        self.assertEqual(engine.read_through("readyok"), ["readyok"])
        self.assertEqual(completed_search(), baseline)


    def test_same_colour_bishops_do_not_earn_bishop_pair(self):
        # These separated squares do not block each other's mobility. The piece
        # scores from single-bishop controls therefore add exactly unless there
        # is a genuine opposite-colour bishop pair.
        def bishop_scores(board):
            self.engine.send("position fen " + board + " w - - 0 1", "eval", "isready")
            row = next(x for x in self.engine.read_through("readyok") if "Bishops |" in x)
            return tuple(map(int, row.split("|")[1].split()))
        c1 = bishop_scores("7k/8/8/8/8/8/8/K1B5")
        for file_rank, extra in (("6B1", False), ("5B2", True)):
            solo = bishop_scores("7k/8/8/8/8/" + file_rank + "/8/K7")
            pair = bishop_scores("7k/8/8/8/8/" + file_rank + "/8/K1B5")
            bonus = tuple(val-a-b for val, a, b in zip(pair, c1, solo))
            if extra:
                self.assertTrue(all(val > 0 for val in bonus), bonus)
            else:
                self.assertEqual(bonus, (0, 0))

    def test_outpost_on_same_file_as_contested_square(self):
        # Enemy pawn on e5 controls d4, but cannot challenge the knight on d6.
        # Moving a remote pawn from a3 to c3 also supports d4 and must not
        # invalidate the outpost on d6. Check both colours.
        for left, right in (
            ("7k/8/3N4/2P1p3/8/P7/8/K7 w", "7k/8/3N4/2P1p3/8/2P5/8/K7 w"),
            ("k7/8/p7/8/2p1P3/3n4/8/7K b", "k7/8/2p5/8/2p1P3/3n4/8/7K b"),
        ):
            def knights(fen):
                self.engine.send(f"position fen {fen} - - 0 1", "eval", "isready")
                return next(row for row in self.engine.read_through("readyok") if "Knights |" in row)
            self.assertEqual(knights(left), knights(right))

    def test_completed_and_interrupted_multipv_agree_with_bestmove(self):
        self.engine.send("setoption name Threads value 1", "setoption name Hash value 16",
                         "setoption name MultiPV value 2")
        for command, completed_depth in (("go depth 3", 3), ("go nodes 62", 1)):
            with self.subTest(command=command):
                self.engine.send("ucinewgame", "isready")
                self.engine.read_through("readyok")
                lines = self.search("position startpos", command)
                by_depth = {}
                for line in lines:
                    if not line.startswith("info depth ") or " pv " not in line:
                        continue
                    row = line.split()
                    pv = int(row[row.index("multipv") + 1])
                    score = row.index("score") + 1
                    self.assertEqual(row[score], "cp", line)
                    self.assertNotIn("upperbound", row)
                    self.assertNotIn("lowerbound", row)
                    by_depth.setdefault(int(row[2]), []).append(
                        (pv, int(row[score + 1]), row[row.index("pv") + 1])
                    )
                self.assertEqual(sorted(by_depth), list(range(1, completed_depth + 1)), lines)
                for rows in by_depth.values():
                    self.assertEqual([row[0] for row in rows], [1, 2], rows)
                    self.assertGreaterEqual(rows[0][1], rows[1][1], rows)
                    self.assertNotEqual(rows[0][2], rows[1][2], rows)
                self.assertEqual(lines[-1].split()[1], by_depth[completed_depth][0][2], lines)

    def test_new_game_resets_learned_search_history(self):
        def snapshot():
            self.engine.send("ucinewgame", "isready")
            self.engine.read_through("readyok")
            lines = self.search("position startpos", "go depth 8")
            last = next(line.split() for line in reversed(lines) if line.startswith("info depth 8 "))
            return (last[last.index("score")+1:last.index("score")+3], last[last.index("nodes")+1],
                    last[last.index("pv")+1:])

        self.assertEqual(snapshot(), snapshot())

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

    def test_forcing_endgame_uses_bounded_extensions(self):
        # Independent synthetic material setup with abundant checks and evasions.
        lines = self.search(
            "position fen 8/r3r3/5Q2/6K1/8/8/4k3/5n1N w - - 0 1",
            "go depth 8",
        )
        depths = [tuple(map(int, line.split()[2:5:2])) for line in lines
                  if line.startswith("info depth ") and " seldepth " in line]
        self.assertEqual(depths[-1][0], 8, lines)
        self.assertTrue(any(sel_depth > depth for depth, sel_depth in depths), depths)
        # Full-search extension limits are checked separately by the native
        # callback test. The UCI figure also includes quiescence continuations.
        self.assertLess(max(sel_depth for _, sel_depth in depths), 40, depths)

    def test_depth_one_search_includes_quiet_promotion(self):
        lines = self.search("position fen 7k/8/8/8/8/8/p7/7K w - - 0 1", "go depth 1 searchmoves h1h2")
        info = next(line for line in lines if line.startswith("info depth 1 "))
        self.assertRegex(info, r" score cp -[6-9][0-9]{2} ")
        self.assertIn(" pv h1h2 a2a1q", info)
        self.assertRegex(lines[-1], r"^bestmove h1h2(?: |$)")

    def test_depth_one_stalemate_is_draw_not_stand_pat(self):
        for position, move in (("7k/5K2/4Q3/8/8/8/8/8 w - - 0 1", "e6g6"),
                               ("8/8/8/8/8/4q3/5k2/7K b - - 0 1", "e3g3")):
            with self.subTest(position=position):
                self.engine.send("ucinewgame")
                lines = self.search(f"position fen {position}", f"go depth 1 searchmoves {move}")
                self.assertTrue(any(" score cp 0 " in line for line in lines), lines)
                self.assertEqual(lines[-1], f"bestmove {move}")

    def test_depth_one_mate_and_quiet_king_escape_are_not_stalemates(self):
        self.engine.send("ucinewgame")
        lines = self.search("position fen 7k/8/5KQ1/8/8/8/8/8 w - - 0 1",
                            "go depth 1 searchmoves g6g7")
        self.assertTrue(any(" score mate 1 " in line for line in lines), lines)
        self.assertEqual(lines[-1], "bestmove g6g7")
        self.engine.send("ucinewgame")
        lines = self.search("position fen 7k/5K2/4Q3/8/8/8/8/8 w - - 0 1",
                            "go depth 1 searchmoves e6d5")
        self.assertTrue(any(" score cp " in line and " score cp 0 " not in line for line in lines), lines)
        self.assertRegex(lines[-1], r"^bestmove e6d5(?: |$)")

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

    def test_transposition_does_not_reuse_a_different_halfmove_clock(self):
        def score(clock):
            lines = self.search(
                f"position fen 7k/5K2/4Q3/8/8/8/8/8 w - - {clock} 1",
                "go depth 1 searchmoves e6d6",
            )
            self.assertEqual(lines[-1].split()[1], "e6d6")
            return int(next(line.split(" score cp ", 1)[1].split()[0] for line in lines if " score cp " in line))

        cold = {}
        for clock in (0, 98):
            self.engine.send("ucinewgame")
            cold[clock] = score(clock)
        self.assertGreater(cold[0] - cold[98], 500, cold)

        for first, second in ((0, 98), (98, 0)):
            with self.subTest(first=first, second=second):
                self.engine.send("ucinewgame")
                self.assertEqual(score(first), cold[first])
                self.assertEqual(score(second), cold[second])

    def root_tt_entry(self):
        self.engine.send("probett")
        lines = self.engine.read_through(("Bound: ", "No transposition table entry found"))
        if lines[-1].startswith("No transposition table entry found"):
            return None
        return dict(line.split(": ", 1) for line in lines if line.startswith(("Depth: ", "Move: ", "Score: ", "Bound: ")))

    def test_later_multipv_does_not_replace_pv1_root_entry(self):
        self.engine.send("setoption name MultiPV value 2")
        lines = self.search("position startpos", "go depth 4")
        pv1, pv2 = (
            next(line.split(" pv ", 1)[1].split()[0] for line in lines
                 if line.startswith("info depth 4 ") and f" multipv {i} pv " in line)
            for i in (1, 2)
        )
        self.assertNotEqual(pv1, pv2)
        self.assertEqual(lines[-1].split()[1], pv1)
        entry = self.root_tt_entry()
        self.assertIsNotNone(entry)
        self.assertEqual(entry["Move"], pv1)
        self.assertEqual(entry["Bound"], "EXACT")

    def test_searchmoves_does_not_store_or_overwrite_full_root_entry(self):
        restricted = "go depth 4 searchmoves h2h3"
        with self.subTest(cache="cold"):
            lines = self.search("position startpos", restricted)
            self.assertEqual(lines[-1].split()[1], "h2h3")
            self.assertIsNone(self.root_tt_entry())

        self.engine.send("ucinewgame")
        lines = self.search("position startpos", "go depth 4")
        full = self.root_tt_entry()
        self.assertIsNotNone(full)
        self.assertEqual(full["Bound"], "EXACT")
        self.assertEqual(full["Move"], lines[-1].split()[1])
        self.assertNotEqual(full["Move"], "h2h3")
        self.search("position startpos", restricted)
        self.assertEqual(self.root_tt_entry(), full)

    def test_position_and_newgame_discard_old_history(self):
        old = "position fen 7k/8/5KQ1/8/8/8/8/8 w - - 0 53 moves g6h6 h8g8 h6g6 g8h8 g6g7"
        new = "position fen 7k/8/5K1Q/8/8/8/8/8 b - - 7 56 moves h8g8 h6g6 g8h8"
        for setup in ([], [old], [old, "ucinewgame"]):
            self.engine.send("ucinewgame")
            lines = self.search(*setup, new, "go depth 3")
            self.assertEqual(lines[-1], "bestmove g6g7")

    def test_claimable_threefold_requires_two_pre_root_occurrences(self):
        # Black is down a queen. Completing one knight cycle is not a
        # claim; completing two returns to the same position a third time.
        fen = "rnb1kbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
        cycle = "g1f3 g8f6 f3g1 f6g8"
        for before, draw in (("", False), (cycle + " ", True)):
            self.engine.send("ucinewgame")
            lines = self.search(f"position fen {fen} moves {before}g1f3 g8f6 f3g1",
                                "go depth 1 searchmoves f6g8")
            score = int(next(line.split(" score cp ", 1)[1].split()[0] for line in lines if " score cp " in line))
            self.assertEqual(lines[-1], "bestmove f6g8")
            if draw:
                self.assertEqual(score, 0)
            else:
                self.assertLess(score, -300)

    def test_threefold_counts_unusable_en_passant_targets(self):
        moves = "g8f6 g1f3 f6g8 f3g1 g8f6 g1f3 f6g8"
        for fen, draw in (
            ("rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNB1KBNR b KQkq e3 0 1", True),
            ("3k2n1/8/8/8/3pP3/8/8/Q2R2NK b - e3 0 1", True),  # d4 pawn pinned
            ("1k4n1/8/8/8/3pP3/8/8/Q2R2NK b - e3 0 1", False),  # d4xe3 legal
        ):
            with self.subTest(fen=fen):
                self.engine.send("ucinewgame")
                lines = self.search(f"position fen {fen} moves {moves}", "go depth 1 searchmoves f3g1")
                score = int(next(line.split(" score cp ", 1)[1].split()[0] for line in lines if " score cp " in line))
                self.assertEqual(score == 0, draw)

    def test_same_colour_promoted_bishops_cannot_mate(self):
        for bishops, draw in (("2B5", True), ("3B4", False)):
            self.engine.send("ucinewgame")
            lines = self.search(f"position fen 6k1/8/8/8/4B3/8/{bishops}/K7 w - - 0 1",
                                "go depth 1 searchmoves e4d3")
            score = int(next(line.split(" score cp ", 1)[1].split()[0] for line in lines if " score cp " in line))
            self.assertEqual(score == 0, draw)

    def test_kpk_opposition_and_rook_pawn_in_classical_eval(self):
        # The same central-pawn placement is a draw with White to move
        # and a forced win for White with Black to move.
        positions = (
            ("8/8/8/4k3/8/4K3/4P3/8 w - - 0 1", True),
            ("8/8/8/4k3/8/4K3/4P3/8 b - - 0 1", False),
            ("k7/P7/K7/8/8/8/8/8 w - - 0 1", True),
            ("8/7p/5k2/8/8/6K1/8/8 b - - 0 1", True),
            ("8/3p4/8/3k4/8/3K4/8/8 b - - 0 1", False),
        )
        for fen, draw in positions:
            with self.subTest(fen=fen):
                self.engine.send(f"position fen {fen}", "eval")
                lines = self.engine.read_through("Total evaluation: ")
                self.assertEqual("KPK table: theoretical draw" in lines, draw)
                self.assertEqual(lines[-1].split()[2] == "0", draw)

    def test_classical_wrong_bishop_corner_fortress(self):
        cases = (
            ("k7/P4K2/8/8/8/8/5B2/8 w - - 45 209", True),  # wrong bishop, a-file
            # The bare king can hold the corner from any neighbour, on either turn.
            ("1k6/8/P7/8/5K2/8/5B2/8 b - - 0 1", True),
            ("1k6/8/P7/8/5K2/8/5B2/8 w - - 0 1", True),
            ("8/k7/P7/8/5K2/8/3B4/8 w - - 0 1", True),
            ("8/1k6/8/P7/5K2/8/5B2/8 b - - 0 1", True),
            ("8/5b2/8/5k2/8/p7/8/1K6 w - - 0 1", True),
            ("6k1/8/7P/8/2K5/8/2B5/8 b - - 0 1", True),
            # A right-coloured bishop or a king another square away is out of scope.
            ("1k6/8/P7/8/5K2/8/4B3/8 b - - 0 1", False),
            ("8/8/1k6/P7/5K2/8/5B2/8 b - - 0 1", False),
            ("8/5b2/8/8/8/8/p4k2/K7 b - - 45 209", True),  # color reflection
            ("7k/2K4P/8/8/8/8/2B5/8 w - - 0 1", True),    # file reflection
            ("k7/P7/1K6/8/8/8/4B3/8 w - - 0 1", False),    # right bishop, table win
            ("7k/P4K2/8/8/8/8/5B2/8 w - - 0 1", False),    # king outside corner
            ("k7/P4K2/8/8/8/8/4PB2/8 w - - 0 1", False),   # second pawn
        )
        for fen, draw in cases:
            with self.subTest(fen=fen):
                self.engine.send(f"position fen {fen}", "eval")
                lines = self.engine.read_through("Total evaluation: ")
                self.assertEqual("Wrong bishop and rook pawn: corner fortress draw" in lines, draw)
                if draw:
                    self.assertIn("Total evaluation: 0 (white side)", lines)

    def test_quiescence_sees_the_quiet_corner_fortress(self):
        # The forced bishop move hands the defender a quiet trip to the
        # promotion corner. Static quiescence must not price it as winning.
        for fen, move in (
            ('1k6/8/P7/8/5K2/8/5B2/8 w - - 0 1', 'f2b6'),
            ('8/5b2/8/5k2/8/p7/8/1K6 b - - 0 1', 'f7g8'),
        ):
            with self.subTest(fen=fen, move=move):
                lines = self.search("ucinewgame", f"position fen {fen}", f"go depth 1 searchmoves {move}")
                score = next(line for line in lines if line.startswith("info depth 1 "))
                self.assertIn(" score cp 0 ", score)
                self.assertEqual(lines[-1], "bestmove " + move)

    def terminal_work(self, lines):
        # No stale fields from the previous root report and no duplicate final frame.
        terminal = [line for line in lines if line.startswith("info nodes ")]
        self.assertEqual(terminal, [lines[-2]], lines)
        self.assertTrue(lines[-1].startswith("bestmove "), lines)
        parts = terminal[0].split()
        self.assertEqual(len(parts), 7)
        self.assertEqual(parts[0], "info")
        self.assertEqual(parts[1::2], ["nodes", "time", "nps"])
        nodes, ms, nps = map(int, parts[2::2])
        self.assertGreaterEqual(ms, 0)
        self.assertGreaterEqual(nodes, 0)
        self.assertEqual(nps, (nodes * 1000 // ms) if ms else 0)
        for line in lines:
            if line.startswith("info depth ") and " pv " in line:
                fields = line.split()
                self.assertGreaterEqual(nodes, int(fields[fields.index("nodes") + 1]))
                self.assertGreaterEqual(ms, int(fields[fields.index("time") + 1]))
        return nodes, ms

    def test_final_work_covers_timed_search_and_early_terminal(self):
        nodes, ms = self.terminal_work(self.search("position startpos", "go movetime 60"))
        self.assertGreater(nodes, 0)
        self.assertGreater(ms, 0)
        # Already checkmated: no work must leak from a preceding search.
        for limit in ("nodes 100000", "movetime 60"):
            rows = self.search("position fen 7k/6Q1/6K1/8/8/8/8/8 b - - 0 1", "go " + limit)
            self.assertEqual(self.terminal_work(rows)[0], 0)
            self.assertEqual(rows[-1], "bestmove 0000")
        # Mate in one: report actual work rather than the nominal node budget.
        rows = self.search("position fen 7k/8/5KQ1/8/8/8/8/8 w - - 0 1",
                           "go nodes 100000 searchmoves g6g7")
        nodes, _ = self.terminal_work(rows)
        self.assertGreater(nodes, 0)
        self.assertLess(nodes, 100000)
        self.assertTrue(rows[-1].startswith("bestmove g6g7"), rows)

    def test_nodes_respect_shared_limit(self):
        for threads in (1, 2):
            self.engine.send(f"setoption name Threads value {threads}")
            for count in (1, 17, 2050):
                with self.subTest(threads=threads, count=count):
                    lines = self.search("ucinewgame", "position startpos", f"go nodes {count}")
                    self.assertEqual(self.terminal_work(lines)[0], count)
                    self.assertRegex(lines[-1], r"^bestmove [a-h][1-8]")


    def test_searchmoves_interleaved_with_limits(self):
        for command in (
            "go nodes 256 searchmoves a2a3",
            "go searchmoves a2a3 nodes 256",
            "go movetime 1000 searchmoves a2a3 h2h4 extension_token nodes 256 depth 14",
            "   go\tsearchmoves  a2a3\tnodes\t256",
            "go extension_token searchmoves a2a3 nodes 256",
            "go nodes 3junk searchmoves a2a3 nodes 256",
            "go nodes searchmoves a2a3 nodes 256",
        ):
            with self.subTest(command=command):
                lines = self.search("position startpos", command)
                self.assertEqual(self.terminal_work(lines)[0], 256)
                allowed = {"a2a3", "h2h4"} if "h2h4" in command else {"a2a3"}
                roots = {line.split(" pv ", 1)[1].split()[0] for line in lines if " pv " in line}
                roots.add(lines[-1].split()[1])
                self.assertLessEqual(roots, allowed, lines)

    def test_explicit_empty_or_illegal_searchmoves_remain_restricted(self):
        for command in ("go searchmoves nodes 256", "go searchmoves a2a5 nodes 256"):
            with self.subTest(command=command):
                self.assertEqual(self.search("position startpos", command)[-1], "bestmove 0000")

    def test_oversized_integer_does_not_drop_valid_movetime(self):
        lines = self.search("go movetime 25 nodes 99999999999999999999999999", timeout=1)
        self.assertRegex(lines[-1], r"^bestmove [a-h][1-8][a-h][1-8]")

    def test_bare_and_infinite_go_hold_solved_result(self):
        for command in ("go", "go infinite"):
            with self.subTest(command=command):
                self.engine.send("position fen 7k/8/5KQ1/8/8/8/8/8 w - - 0 1", command)
                first = self.engine.read_through("info depth 2 ")
                self.assertTrue(any("score mate 1" in line for line in first), first)
                self.engine.send("isready")
                ready = self.engine.read_through("readyok", timeout=0.75)
                self.assertFalse(any(line.startswith("bestmove ") for line in ready), ready)
                with self.assertRaisesRegex(AssertionError, "Timed out"):
                    self.engine.read_through("bestmove ", timeout=0.1)
                self.assertEqual(self.search("stop")[-1], "bestmove g6g7")
                with self.assertRaisesRegex(AssertionError, "Timed out"):
                    self.engine.read_through("bestmove ", timeout=0.05)

    def test_hash_allocated_before_ready_on_linux(self):
        # Verify allocation before readyok independently of first-move timing.
        status = Path(f"/proc/{self.engine.process.pid}/status")
        if not sys.platform.startswith("linux") or not status.exists():
            self.skipTest("Linux process RSS counters are unavailable")

        def resident_kib():
            entries = status.read_text().splitlines()
            for entry in entries:
                if entry.startswith("VmRSS:"):
                    return int(entry.split()[1])
            self.skipTest("Linux process RSS counters are unavailable")

        initial = resident_kib()
        self.engine.send("setoption name Hash value 64", "isready")
        self.engine.read_through("readyok")
        self.assertGreaterEqual(resident_kib() - initial, 24 * 1024)
        self.assertRegex(
            self.search("position startpos", "go wtime 40 btime 40 winc 0 binc 0")[-1],
            r"^bestmove [a-h][1-8][a-h][1-8]",
        )

    def test_invalid_hash_values_leave_engine_ready_and_searching(self):
        self.engine.send(
            "setoption name Hash value 0",
            "setoption name Hash value -1",
            "setoption name Hash value 99999999999999999999",
            "setoption name Hash value 64junk",
            "isready",
        )
        lines = self.engine.read_through("readyok")
        self.assertEqual(lines.count("info string Invalid Hash size"), 4)
        self.assertEqual(self.terminal_work(self.search("go nodes 17"))[0], 17)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Usage: uci_regressions.py PATH_TO_STORM_CLI [unittest options]")
    EXECUTABLE = Path(sys.argv.pop(1)).resolve()
    unittest.main(verbosity=2)
