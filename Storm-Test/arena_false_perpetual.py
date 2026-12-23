#!/usr/bin/env python3
"""Fixed-work diagnostics for the Arena false-perpetual game. Requires python-chess."""
import argparse
import json
from pathlib import Path
import sys

import chess
import chess.engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "Scripts"))
from replay_pgn import probe, read_root

PGN = Path(__file__).with_name("fixtures") / "arena-false-perpetual.pgn"
# Freeze the roots as well as the original move history, independently of PGN comments.
ROOTS = {
    "28w": ("1q4k1/2b1rpp1/2p2n1p/1pPbN3/3P1B2/3B3P/3Q1PP1/R5K1 w - - 2 28", "Bxh6"),
    "28b": ("1q4k1/2b1rpp1/2p2n1B/1pPbN3/3P4/3B3P/3Q1PP1/R5K1 b - - 0 28", "gxh6"),
    "32b": ("1q3k2/5p2/2p2n1Q/1pPbb3/8/3B3P/5PP1/R5K1 b - - 3 32", "Ke7"),
    "36w": ("1q6/4kp2/R1p1b3/1pP1b3/4Qn2/3B3P/5PP1/6K1 w - - 10 36", "Qh7"),
    "36b": ("1q6/4kp1Q/R1p1b3/1pP1b3/5n2/3B3P/5PP1/6K1 b - - 11 36", "Qb7"),
}


def roots():
    for label, (fen, san) in ROOTS.items():
        board, played = read_root(PGN, label)
        if board.fen() != fen or played is None or board.san(played) != san:
            raise ValueError(f"{label}: PGN no longer matches the frozen root/played move")
        yield label, board


def black_advantage(row, threshold):
    report = row["last_exact"]
    if report is None:
        raise ValueError("no exact score in UCI output")
    if report["white_cp"] is not None:
        return report["white_cp"] <= -threshold
    return report["white_mate"] is not None and report["white_mate"] < 0


def checks(rows):
    return {
        "28w_avoids_unsound_sacrifice": rows["28w"]["bestmove"] != "Bxh6",
        "28b_recognizes_black_edge": black_advantage(rows["28b"], 75),
        "32b_avoids_repeating_king_retreat": rows["32b"]["bestmove"] != "Kg8",
        "36w_avoids_Qh7": rows["36w"]["bestmove"] != "Qh7",
        "36b_recognizes_decisive_edge": black_advantage(rows["36b"], 200),
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("engine", type=Path)
    p.add_argument("--require-quality", action="store_true", help="exit 1 if any quality target is missed")
    args = p.parse_args()
    limit = chess.engine.Limit(nodes=1200000)
    rows = {label: probe(args.engine, board, None, limit, 32) for label, board in roots()}
    targets = checks(rows)
    print(json.dumps({"nodes_per_root": limit.nodes, "hash_mib": 32, "searches": rows,
                      "targets": targets, "all_targets_met": all(targets.values())}, indent=2))
    return int(args.require_quality and not all(targets.values()))


if __name__ == "__main__":
    sys.exit(main())
