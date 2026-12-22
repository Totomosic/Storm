"""Exercise the UCI match entry point and result snapshots with a legal test engine."""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lab_matches import (run_matches, opening_selection, summarize_control, _empty_metrics)

FAKE = r'''#!{python}
import sys
sys.path.insert(0, {vendor!r})
sys.path.insert(0, {fallback!r})
import chess
board = chess.Board()
for line in sys.stdin:
    parts = line.strip().split()
    if not parts:
        continue
    c = parts[0]
    if c == "uci":
        print("id name Fixture")
        print("option name Hash type spin default 32 min 1 max 512")
        print("option name Threads type spin default 1 min 1 max 4")
        print("uciok", flush=True)
    elif c == "isready":
        print("readyok", flush=True)
    elif c == "position":
        if parts[1] == "startpos":
            board = chess.Board()
            if "moves" in parts:
                for move in parts[parts.index("moves")+1:]: board.push_uci(move)
        elif parts[1] == "fen":
            board = chess.Board(" ".join(parts[2:8]))
            if "moves" in parts:
                for move in parts[parts.index("moves")+1:]: board.push_uci(move)
    elif c == "go":
        choices = sorted(board.legal_moves, key=lambda m: m.uci())
        move = choices[0]
        for test in choices:
            board.push(test); mate = board.is_checkmate(); board.pop()
            if mate:
                move = test; break
        print("info depth 1 score cp 12 nodes 1000 time 5 pv", move.uci(), flush=True)
        print("bestmove", move.uci(), flush=True)
    elif c == "quit":
        break
'''


class MatchesTest(unittest.TestCase):
    def setUp(self):
        # Production always uses required sandbox; tests substitute only the
        # wrapper boundary for the fixed, generated local fixture engine.
        self.wrapper = patch("lab_matches._engine_process", lambda p: ([p], dict(os.environ)))
        self.wrapper.start()
        self.addCleanup(self.wrapper.stop)

    def test_book_is_deterministic(self):
        a, hash_a = opening_selection(17, 32)
        b, hash_b = opening_selection(17, 32)
        self.assertEqual(a, b)
        self.assertEqual(hash_a, hash_b)
        self.assertEqual(len(set(x["id"] for x in a)), 32)
        self.assertNotEqual(a, opening_selection(18, 32)[0])

    def test_unfinished_not_scored(self):
        def game(score, color, idx):
            return dict(score=score, candidate_color=color, pair_index=idx,
                        baseline=_empty_metrics(), candidate=_empty_metrics())
        g = [game(1, "white", 0), game(.5, "black", 0),
             game(None, "white", 1), game(0, "black", 1)]
        out = summarize_control(100, 2, g, 2)
        self.assertEqual(out["score_pct"], None)
        self.assertEqual(out["unfinished"], 1)
        self.assertEqual(out["complete_pairs"], 1)
        self.assertAlmostEqual(out["paired_score_pct"], 75.0)
        self.assertAlmostEqual(out["score_lower_pct"], 37.5)
        self.assertAlmostEqual(out["score_upper_pct"], 62.5)

    def fake(self, temp):
        p = pathlib.Path(temp) / "fixture-engine"
        p.write_text(FAKE.format(python=sys.executable, vendor=str(ROOT / "vendor"),
                                 fallback=str(ROOT.parent / "storm-match" / "vendor")))
        p.chmod(0o700)
        return str(p)

    def test_end_to_end_two_controls_capped(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.fake(temp)
            out = pathlib.Path(temp) / "output"
            events = []
            cfg = dict(times_ms=[100, 1000], pairs=1, seed=17, max_plies=2, hash_mb=32)
            r = run_matches(fixture, fixture, cfg, out, events.append, lambda: False)
            self.assertEqual(r["status"], "complete")
            self.assertEqual(r["completed_games"], 4)
            self.assertEqual(r["benchmark"]["roots"], 1)
            self.assertAlmostEqual(r["benchmark"]["nps_change_pct"], 0.0)
            self.assertEqual(r["controls"][0]["games"][0]["opening_id"],
                             r["controls"][1]["games"][0]["opening_id"])
            for control in r["controls"]:
                self.assertEqual(control["unfinished"], 2)
                self.assertEqual(control["score_pct"], None)
                self.assertAlmostEqual(control["baseline_nps"], 200000)
                self.assertAlmostEqual(control["candidate_nps"], 200000)
                self.assertEqual({g["candidate_color"] for g in control["games"]},
                                 {"white", "black"})
                self.assertEqual(control["baseline"]["moves"], 2)
            self.assertEqual(json.loads((out / "results.json").read_text()), r)
            self.assertEqual((out / "matches.pgn").read_text().count('[Result "*"]'), 4)
            self.assertEqual(events[-1]["completed_games"], 4)

    def test_decided_pair_two_colors(self):
        # Fools mate is an unbalanced forced-win root. Both colors must be
        # swapped, so identical fixture engines produce one win and one loss.
        import chess
        moves = ["f2f3", "e7e5", "g2g4"]
        board = chess.Board()
        for move in moves:
            board.push_uci(move)
        book = [{"id": "test", "moves": moves, "fen": board.fen()}]
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.fake(temp)
            cfg = dict(times_ms=[100], pairs=1, seed=17, max_plies=5, hash_mb=32)
            with patch("lab_matches.opening_selection", return_value=(book, "fixture")):
                r = run_matches(fixture, fixture, cfg, pathlib.Path(temp) / "out",
                                lambda e: None, lambda: False)
            c = r["controls"][0]
            self.assertEqual(c["wins"], 1)
            self.assertEqual(c["losses"], 1)
            self.assertEqual(c["unfinished"], 0)
            self.assertEqual(c["score_pct"], 50)
            self.assertEqual(c["paired_score_pct"], 50)
            self.assertEqual(c["complete_pairs"], 1)
            self.assertIsNone(c["paired_ci95_pct"])

    def test_curated_suite_selection_metadata_and_isolation(self):
        import chess
        import hashlib
        from lab_matches import suite_catalog
        board = chess.Board()
        moves = ["f2f3", "e7e5", "g2g4"]
        for move in moves:
            board.push_uci(move)
        row = dict(id="imbal-test", name="Forcing pawn attack", fen=board.fen(),
                   moves=moves, tags=["kingside attack"], notes="Fixture root",
                   reference={"engine": "test"})
        with tempfile.TemporaryDirectory() as temp:
            temp = pathlib.Path(temp)
            fake = self.fake(temp)
            (temp / "openings.json").write_bytes((ROOT / "openings.json").read_bytes())
            imbalance = temp / "imbalanced.json"
            imbalance.write_text(json.dumps({"id": "imbalanced", "description": "test",
                                             "positions": [row]}))
            cfg = dict(times_ms=[100, 200], pairs=1, seed=17, max_plies=5, hash_mb=32,
                       suite="imbalanced")
            out = temp / "out"
            with patch("lab_matches.HERE", temp):
                standard, hash_std = opening_selection(17, 1)
                selected, hash_imb = opening_selection(17, 1, "imbalanced")
                self.assertNotEqual(standard[0]["id"], selected[0]["id"])
                self.assertNotEqual(hash_std, hash_imb)
                self.assertEqual(hash_imb, hashlib.sha256(imbalance.read_bytes()).hexdigest())
                self.assertEqual(suite_catalog()[1]["max_pairs"], 1)
                with self.assertRaises(ValueError):
                    opening_selection(17, 2, "imbalanced")
                for bad in ["../openings", None, ["standard"]]:
                    with self.assertRaises(ValueError):
                        opening_selection(17, 1, bad)
                with self.assertRaises(ValueError):
                    opening_selection(-1, 1, "imbalanced")
                r = run_matches(fake, fake, cfg, out, lambda e: None, lambda: False)
            self.assertEqual(r["suite"], "imbalanced")
            self.assertEqual(r["config"]["suite"], "imbalanced")
            self.assertEqual(r["opening_sha256"], hash_imb)
            self.assertEqual(r["selected_openings"][0]["reference"], {"engine": "test"})
            self.assertEqual(r["selected_openings"][0]["tags"], ["kingside attack"])
            self.assertEqual(r["benchmark"]["samples"][0]["opening_name"], row["name"])
            for c in r["controls"]:
                self.assertEqual(c["score_pct"], 50)
                self.assertEqual(len(c["games"]), 2)
                self.assertTrue(all(g["opening_id"] == row["id"] and
                                    g["opening_name"] == row["name"] and
                                    g["suite"] == "imbalanced" for g in c["games"]))
            pgn = (out / "matches.pgn").read_text()
            self.assertEqual(pgn.count('[OpeningSuite "imbalanced"]'), 4)
            self.assertEqual(pgn.count('[Opening "Forcing pawn attack"]'), 4)

    def test_cancel_retains_progress(self):
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.fake(temp)
            out = pathlib.Path(temp) / "output"
            stop = False
            def report(e):
                nonlocal stop
                if e.get("phase") == "match" and e["completed_games"] == 1:
                    stop = True
            cfg = dict(times_ms=[100, 200], pairs=1, seed=17, max_plies=2, hash_mb=32)
            r = run_matches(fixture, fixture, cfg, out, report, lambda: stop)
            self.assertEqual(r["status"], "cancelled")
            self.assertEqual(r["completed_games"], 1)
            self.assertEqual(r["total_games"], 4)
            self.assertEqual(r["controls"][0]["unfinished"], 1)
            self.assertEqual(r["controls"][1]["completed_games"], 0)
            self.assertEqual((out / "matches.pgn").read_text().count('[Result "*"]'), 1)


if __name__ == "__main__":
    unittest.main()
