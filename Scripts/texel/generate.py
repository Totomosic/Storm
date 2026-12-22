"""Generate local, replay-verifiable strong-engine PGNs. No external service."""
import argparse
import concurrent.futures
import hashlib
import json
from pathlib import Path

import chess
import chess.engine
import chess.pgn


def play(task):
    index, line, leg, executable, nodes, cap, digest = task
    game = chess.pgn.Game()
    board = game.board()
    node = game
    for uci in line:
        move = board.parse_uci(uci)
        node = node.add_variation(move)
        board.push(move)
    limits = nodes if leg == 0 else nodes[::-1]
    with chess.engine.SimpleEngine.popen_uci(executable) as engine:
        engine.configure({"Threads": 1, "Hash": 16})
        name = engine.id["name"]
        game.headers.update({
            "Event": "Texel local strong-engine self-play", "Site": "local",
            "Round": f"{index+1}.{leg+1}", "White": f"{name} {limits[0]} nodes",
            "Black": f"{name} {limits[1]} nodes", "BookPly": str(len(line)),
            "EngineSHA256": digest,
        })
        # Fresh UCI process per leg; no tablebases. A single engine instance
        # plays both colours, so it may reuse search memory within a game.
        while True:
            outcome = board.outcome()
            if outcome:
                result, reason = outcome.result(), outcome.termination.name.lower()
                break
            if board.is_repetition(3) or board.is_fifty_moves():
                result = "1/2-1/2"
                reason = "threefold" if board.is_repetition(3) else "50_move"
                break
            if len(board.move_stack) >= cap:
                result, reason = "*", "ply_cap"
                break
            n = limits[0 if board.turn == chess.WHITE else 1]
            move = engine.play(board, chess.engine.Limit(nodes=n), game=game).move
            if not move or move not in board.legal_moves:
                raise ValueError(f"illegal engine response at {board.fen()}")
            node = node.add_variation(move)
            board.push(move)
    game.headers.update({"Result": result, "Termination": reason})
    return str(game)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--engine", required=True, type=Path)
    p.add_argument("--openings", required=True, type=Path,
                   help='JSON {"openings":[{"moves":["e2e4", ...]}, ...]}')
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--nodes", nargs=2, type=int, default=[2000, 5000])
    p.add_argument("--workers", type=int, default=2)
    p.add_argument("--cap", type=int, default=400)
    p.add_argument("--roots", type=int, default=40)
    args = p.parse_args()
    if min(*args.nodes, args.workers, args.cap, args.roots) < 1:
        p.error("all counts must be positive")
    lines = json.loads(args.openings.read_text())["openings"][:args.roots]
    digest = hashlib.sha256(args.engine.read_bytes()).hexdigest()
    tasks = [(i, r["moves"], j, str(args.engine.resolve()), args.nodes, args.cap, digest)
             for i, r in enumerate(lines) for j in range(2)]
    with args.output.open("x") as out, concurrent.futures.ProcessPoolExecutor(args.workers) as pool:
        for game in pool.map(play, tasks):
            print(game, file=out, end="\n\n", flush=True)


if __name__ == "__main__":
    main()
