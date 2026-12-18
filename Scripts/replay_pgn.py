#!/usr/bin/env python3
"""Replay a position from one local PGN, with fresh unrestricted and forced UCI searches."""
import argparse
import json
from pathlib import Path
import re

import chess
import chess.engine
import chess.pgn


def read_root(path, at):
    with path.open(encoding="utf-8-sig") as handle:
        game = chess.pgn.read_game(handle)
        if game is None or game.errors:
            raise ValueError("PGN is empty or contains illegal moves")
        if chess.pgn.read_game(handle) is not None:
            raise ValueError("expected exactly one PGN game")
    match = re.fullmatch(r"([1-9][0-9]*)([wb])", at)
    if not match:
        raise ValueError("--at must be a move number and side, e.g. 30w or 30b")
    fullmove, turn = int(match[1]), match[2] == "w"
    board = game.board()  # Includes SetUp/FEN and initial fullmove number.
    for move in game.mainline_moves():
        if (board.fullmove_number, board.turn) == (fullmove, turn):
            return board, move
        board.push(move)  # Keep the whole history for legal repetition handling.
    if (board.fullmove_number, board.turn) == (fullmove, turn):
        return board, None
    raise ValueError(f"position {at} not in the PGN main line")


def probe(executable, board, forced, limit, hash_mb):
    # A new process rather than just a cleared hash: no inherited search history.
    with chess.engine.SimpleEngine.popen_uci(str(executable.resolve())) as e:
        opts = {k: v for k, v in (("Threads", 1), ("Hash", hash_mb)) if k in e.options}
        e.configure(opts)
        exact = None
        with e.analysis(board, limit, **({"root_moves": [forced]} if forced else {})) as search:
            for row in search:
                if ("score" in row and row.get("pv")
                        and not row.get("upperbound") and not row.get("lowerbound")):
                    exact = row
            best = search.wait().move
        if best not in board.legal_moves or (forced and best != forced):
            raise ValueError("engine did not return a legal requested root move")
        # In a time-limited search bestmove can differ from the last exact PV;
        # never attach an incomplete or bounded score to the returned move.
        report = None
        if exact:
            score = exact["score"].white()
            report = dict(white_cp=score.score(), white_mate=score.mate(), depth=exact.get("depth"),
                          nodes=exact.get("nodes"), pv=board.variation_san(exact["pv"]))
        return dict(engine=e.id.get("name"), options=opts,
                    forced=board.san(forced) if forced else None,
                    bestmove=board.san(best), last_exact=report)


def positive(raw):
    n = int(raw)
    if n < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return n


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("engine", type=Path)
    p.add_argument("pgn", type=Path)
    p.add_argument("--at", required=True, help="position before e.g. 30w (White) or 30b (Black)")
    p.add_argument("--candidate", action="append", default=[], help="SAN candidate; repeat for several")
    p.add_argument("--hash", type=positive, default=32, metavar="MiB")
    limits = p.add_mutually_exclusive_group()
    limits.add_argument("--movetime", type=positive, metavar="MS", help="default: 200 ms per search")
    limits.add_argument("--nodes", type=positive, help="fixed work for reproducible diagnostics")
    args = p.parse_args()
    try:
        board, played = read_root(args.pgn, args.at)
        if not any(board.legal_moves):
            raise ValueError(f"position {args.at} has no legal moves")
        forced = [board.parse_san(s) for s in args.candidate]
        if any(m not in board.legal_moves for m in forced):
            raise ValueError("candidate is not a legal move")
        if len(set(forced)) != len(forced):
            raise ValueError("duplicate candidate moves")
        budget = {"nodes": args.nodes} if args.nodes else {"movetime_ms": args.movetime or 200}
        limit = (chess.engine.Limit(nodes=args.nodes) if args.nodes
                 else chess.engine.Limit(time=budget["movetime_ms"] / 1000))
        result = dict(at=args.at, start_fen=board.root().fen(), played_uci=[m.uci() for m in board.move_stack],
                      fen=board.fen(), played=board.san(played) if played else None, budget=budget,
                      searches=[probe(args.engine, board, m, limit, args.hash) for m in [None, *forced]])
        print(json.dumps(result, indent=2))
    except (ValueError, OSError, chess.engine.EngineError) as exc:
        p.exit(2, f"replay: {exc}\n")


if __name__ == "__main__":
    main()
