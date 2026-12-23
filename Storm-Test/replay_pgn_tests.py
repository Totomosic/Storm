"""Optional replay-tool tests (requires python-chess; no engine or network required)."""
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import chess
import chess.pgn

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Scripts"))
import replay_pgn


class ReplayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name, "test.pgn")
        # Starting in the middle of a game, with Black to play. Two knight
        # cycles give a known threefold that a bare FEN would throw away.
        board = chess.Board()
        board.turn = chess.BLACK
        board.fullmove_number = 21
        g = chess.pgn.Game.from_board(board)
        node = g
        for u in ["g8f6", "g1f3", "f6g8", "f3g1"] * 2:
            m = board.parse_uci(u)
            board.push(m)
            node = node.add_main_variation(m)
        self.path.write_text(str(g), encoding="utf-8")

    def test_preserve_custom_black_start_and_history(self):
        before, played = replay_pgn.read_root(self.path, "21b")
        self.assertEqual((before.turn, before.fullmove_number), (chess.BLACK, 21))
        self.assertEqual(before.san(played), "Nf6")
        final, played = replay_pgn.read_root(self.path, "25b")
        self.assertEqual(len(final.move_stack), 8)
        self.assertTrue(final.is_repetition(3))
        self.assertFalse(chess.Board(final.fen()).is_repetition(3))
        self.assertIsNone(played)

    def test_last_exact_is_not_a_later_bound_or_the_final_bestmove(self):
        from unittest.mock import MagicMock, patch

        b, _ = replay_pgn.read_root(self.path, "21b")
        nf6, d5 = b.parse_san("Nf6"), b.parse_san("d5")
        fake = MagicMock()
        fake.options = {"Threads": 1, "Hash": 4}
        fake.id = {"name": "test"}
        analysis = fake.analysis.return_value.__enter__.return_value
        analysis.__iter__.return_value = iter([
            {"score": chess.engine.PovScore(chess.engine.Cp(20), chess.BLACK),
             "pv": [nf6], "depth": 5, "nodes": 103},
            {"score": chess.engine.PovScore(chess.engine.Cp(30), chess.BLACK),
             "pv": [d5], "lowerbound": True, "depth": 6, "nodes": 204},
        ])
        analysis.wait.return_value.move = d5
        with patch.object(chess.engine.SimpleEngine, "popen_uci") as spawn:
            spawn.return_value.__enter__.return_value = fake
            row = replay_pgn.probe(Path("mock"), b, None, chess.engine.Limit(nodes=250), 32)
        self.assertEqual(row["bestmove"], "d5")
        self.assertEqual(row["last_exact"], dict(white_cp=-20, white_mate=None, depth=5,
                                                nodes=103, pv="21...Nf6"))
        fake.configure.assert_called_once_with({"Threads": 1, "Hash": 32})

    def test_reject_wrong_forced_bestmove(self):
        from unittest.mock import MagicMock, patch

        b, _ = replay_pgn.read_root(self.path, "21b")
        fake = MagicMock()
        analysis = fake.analysis.return_value.__enter__.return_value
        analysis.wait.return_value.move = b.parse_san("d5")
        with patch.object(chess.engine.SimpleEngine, "popen_uci") as spawn:
            spawn.return_value.__enter__.return_value = fake
            with self.assertRaisesRegex(ValueError, "requested root"):
                replay_pgn.probe(Path("mock"), b, b.parse_san("Nf6"), chess.engine.Limit(nodes=10), 32)

    def test_invalid_roots_and_multiple_games(self):
        for bad in ["21w", "30b", "0b", "23", "24x"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                replay_pgn.read_root(self.path, bad)
        self.path.write_text((self.path.read_text() + "\n\n") * 2)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            replay_pgn.read_root(self.path, "21b")

    def test_arena_false_perpetual_fixture(self):
        import arena_false_perpetual as case

        roots = dict(case.roots())  # Validates five exact FENs and played moves.
        self.assertEqual(set(roots), {"28w", "28b", "32b", "36w", "36b"})
        self.assertEqual(len(roots["28w"].move_stack), 54)
        self.assertIn(roots["28w"].parse_san("Bc2"), roots["28w"].legal_moves)
        self.assertIn(roots["36w"].parse_san("Bb1"), roots["36w"].legal_moves)
        board = roots["32b"].copy()
        self.assertTrue(board.is_check())
        board.push_san("Ke7")
        self.assertFalse(board.is_check())
        self.assertFalse(board.can_claim_threefold_repetition())
        with case.PGN.open(encoding="utf-8") as f:
            game = chess.pgn.read_game(f)
        self.assertEqual(game.headers["Result"], "0-1")
        final = game.end().board()
        self.assertEqual(len(final.move_stack), 168)
        self.assertTrue(final.is_checkmate())
        self.assertEqual(final.result(), "0-1")

    def test_arena_quality_gate_uses_white_pov_and_real_move(self):
        import arena_false_perpetual as case

        def row(move, cp=None, mate=None):
            return dict(bestmove=move, last_exact=dict(white_cp=cp, white_mate=mate))

        rows = {k: row(m, cp) for k, m, cp in (
            ("28w", "Bc2", -8), ("28b", "gxh6", -75), ("32b", "Ke7", -200),
            ("36w", "Bb1", -312), ("36b", "Qb7", -200))}
        self.assertTrue(all(case.checks(rows).values()))
        rows.update({"28w": row("Bxh6", 0), "28b": row("gxh6", -74),
                     "32b": row("Kg8", 0), "36w": row("Qh7", -53),
                     "36b": row("Qb7", mate=3)})
        self.assertFalse(any(case.checks(rows).values()))
        self.assertTrue(case.black_advantage(row("Qb7", mate=-3), 200))
        with self.assertRaisesRegex(ValueError, "no exact score"):
            case.black_advantage({"last_exact": None}, 75)


if __name__ == "__main__":
    unittest.main()
