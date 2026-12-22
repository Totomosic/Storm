"""Regression checks for legal outcome labels and independent sampling units."""
import io
import json
from pathlib import Path
import tempfile
import unittest

import chess
import chess.pgn
from data import (Record, RecordBuilder, Rejected, assign, build, deduplicate,
                  extract, file_sha, opening_keys, position_key, quiet)


def game(result, moves, termination="normal", body_result=None, extra=""):
    return (f'[Event "synthetic regression fixture"]\n[Result "{result}"]\n'
            f'[Termination "{termination}"]\n{extra}\n{moves} {body_result or result}\n\n')


def read(raw):
    parsed = chess.pgn.read_game(io.StringIO(raw), Visitor=RecordBuilder)
    return extract(parsed, "storm_selfplay", 0, 4, 1, 12)


class Corpus(unittest.TestCase):
    def test_result_never_stm_or_header_only(self):
        black_wins = "1. f3 e5 2. g4 Qh4#"
        self.assertEqual(read(game("0-1", black_wins)).label, 0.)
        self.assertEqual(read(game("1-0", "1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7#")).label, 1.)
        for text in (game("1-0", black_wins), game("*", black_wins),
                     game("0-1", black_wins, body_result="1-0"),
                     game("0-1", black_wins, termination="adjudication"),
                     game("0-1", black_wins, termination="time forfeit"),
                     game("1/2-1/2", "1. e4 e5"),
                     game("0-1", "1. e4 e5", termination="resignation")):
            with self.subTest(text=text), self.assertRaises(Rejected):
                read(text)
        no_marker = game("0-1", black_wins).replace("# 0-1", "#")
        with self.assertRaises(Rejected):
            read(no_marker)

    def test_real_vs_pseudo_draw(self):
        repeats = "1. Nf3 Nf6 2. Ng1 Ng8 3. Nf3 Nf6 4. Ng1 Ng8"
        self.assertEqual(read(game("1/2-1/2", repeats, "threefold")).label, .5)
        for r in ("ply_cap", "adjudication", "time forfeit", "abandoned", "50_move"):
            with self.subTest(r=r), self.assertRaises(Rejected):
                read(game("1/2-1/2", repeats, r))
        with self.assertRaises(Rejected):
            read(game("1/2-1/2", "1. Nf3 Nf6 2. Ng1 Ng8", "threefold"))

    def test_draw_claim_and_game_after_automatic_draw(self):
        setup='[SetUp "1"]\n[FEN "r3k3/8/8/8/8/8/8/R3K3 w - - 99 60"]\n'
        self.assertEqual(read(game("1/2-1/2", "60. Ra2", "50_move", extra=setup)).label, .5)
        with self.assertRaises(Rejected):
            read(game("1/2-1/2", "60. Ra2 Ra7", "seventyfive_moves", extra=setup.replace("99 ", "149 ")))

    def test_grouping_ignores_metadata_counters_and_move_order(self):
        start = chess.Board()
        lines = [["g1f3", "g8f6", "d2d4", "d7d5"], ["d2d4", "d7d5", "g1f3", "g8f6"]]
        families = [opening_keys(start, [chess.Move.from_uci(x) for x in line]) for line in lines]
        self.assertEqual(families[0], families[1])
        fen = chess.Board()
        for uci in lines[0]:
            fen.push_uci(uci)
        families.append(opening_keys(fen, []))
        mirror = fen.mirror()
        mirror.halfmove_clock = 92
        families.append(opening_keys(mirror, []))
        self.assertTrue(all(f == families[0] for f in families))
        records = [Record(str(i), "storm_selfplay", 0, k, []) for i,k in enumerate(families)]
        # Bridge joins two previously distinct canonical keys.
        records += [Record("new", "strong_engine", 1, {"other"}, []),
                    Record("bridge", "strong_engine", .5, {"other", *families[0]}, [])]
        self.assertEqual(len(set(assign(records, 1).values())), 1)
        self.assertEqual(assign(records, 1), assign(records[::-1], 1))

    def test_dedup_is_one_vote_per_game_not_one_per_repeat(self):
        b = chess.Board()
        mirror = b.mirror().fen()
        a = Record("a", "storm_selfplay", 0, {"a"}, [b.fen()]*5)
        c = Record("c", "strong_engine", 1, {"b"}, [mirror])
        cross = {"a":("one","train"), "c":("two","validation")}
        self.assertEqual(deduplicate([a,c], cross, 1), ([], 1))
        same = {"a":("one","train"), "c":("two","train")}
        outcomes = set()
        for seed in range(20):
            rows, n = deduplicate([a,c], same, seed)
            self.assertEqual((len(rows),n), (1,0))
            outcomes.add(rows[0]["outcome"])
            self.assertEqual(rows, deduplicate([c,a], same, seed)[0])
        self.assertEqual(outcomes, {0., 1.})

    def test_quiet_filter_no_check_or_free_capture_or_promotion(self):
        self.assertTrue(quiet(chess.Board()))
        for fen in ("4k3/8/8/8/8/8/4r3/4K3 w - - 0 1",
                    "4k3/8/8/8/4q3/3P4/8/4K3 w - - 0 1",
                    "8/P6k/8/8/8/8/8/4K3 w - - 0 1"):
            with self.subTest(fen=fen):
                self.assertFalse(quiet(chess.Board(fen)))

    def test_hash_and_duplicate_accounting(self):
        mate = game("0-1", "1. f3 e5 2. g4 Qh4#")
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            src, manifest = d/"games.pgn", d/"manifest.json"
            src.write_text(mate+mate+game("1/2-1/2", "1. e4 e5", "ply_cap"))
            manifest.write_text(json.dumps(dict(inputs=[dict(source="storm_selfplay",
                path=src.name, sha256=file_sha(src), provenance="Synthetic regression games")])))
            first = build(manifest,d/"out")
            self.assertEqual(build(manifest,d/"repeat"), first)
            counts = first["rejections_and_counts"]["storm_selfplay"]
            self.assertEqual(counts, {"read":3,"verified_games":1,"duplicate_game":1,"unverified_or_nonterminal":1})
            self.assertEqual(first["unique_rows"],0)  # no eligible quiet positions here
            src.write_text(mate)
            with self.assertRaisesRegex(ValueError,"digest mismatch"):
                build(manifest,d/"bad")


if __name__ == "__main__":
    unittest.main()
