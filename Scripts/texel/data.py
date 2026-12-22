"""Build a reproducible, outcome-labelled classical Texel corpus (python-chess)."""
import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path

import chess
import chess.pgn


SOURCES = ("storm_selfplay", "strong_engine")
SPLITS = ("train", "validation", "test")
RESULT = {"1-0": 1.0, "1/2-1/2": 0.5, "0-1": 0.0}
VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5,
         chess.QUEEN: 9, chess.KING: 100}


def digest(*parts):
    return sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


def file_sha(path):
    h = sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def position_key(board):
    """Normalized legal EP, no move counters; colour mirrors share a boundary."""
    return min(board.epd(), board.mirror().epd())


def opening_keys(start, moves, book_plies=16, family_plies=4):
    """Family + book boundary, reusable by a disjoint match-opening selector."""
    b = start.copy(stack=False)
    if b.epd() != chess.Board().epd():
        # The supplied FEN *is* the shared opening, even if the first move differs.
        return {position_key(b)}
    keys = set()
    for i, m in enumerate(moves[:max(book_plies, family_plies)], 1):
        b.push(m)
        if i in (family_plies, book_plies):
            keys.add(position_key(b))
    return keys or {position_key(b)}


class RecordBuilder(chess.pgn.GameBuilder):
    """python-chess normally lets a header mask a contradictory movetext result."""
    def begin_game(self):
        super().begin_game()
        self.game.move_results = []
        self.game.header_results = []

    def visit_header(self, tagname, tagvalue):
        super().visit_header(tagname, tagvalue)
        if tagname == "Result":
            self.game.header_results.append(tagvalue)

    def visit_result(self, result):
        super().visit_result(result)
        self.game.move_results.append(result)


class Rejected(ValueError):
    pass


def white_label(game, board):
    if game.errors:
        raise Rejected("invalid_pgn")
    r = game.headers.get("Result")
    if r not in RESULT or game.header_results != [r] or game.move_results != [r]:
        raise Rejected("missing_or_inconsistent_result")
    raw = game.headers.get("Termination", "").strip().lower().replace("-", "_").replace(" ", "_")
    automatic = board.outcome()
    terminal = automatic.termination.name.lower() if automatic else ""
    # Do not reinterpret an explicit cap, adjudication, time loss, abandonment,
    # or resignation as a legal outcome, even on a coincidentally claimable board.
    normal = raw in ("", "normal")
    if automatic and automatic.result() == r and (normal or raw == terminal):
        return RESULT[r]
    if r == "1/2-1/2" and not automatic:
        if raw in ("threefold", "threefold_repetition", "repetition") and board.can_claim_threefold_repetition():
            return 0.5
        if raw in ("50_move", "fifty_moves", "fifty_move_rule") and board.can_claim_fifty_moves():
            return 0.5
        # In a PGN without a reason a current threefold/fifty is verifiable,
        # but a hypothetical claim on a future move is not evidence of intent.
        if normal and (board.is_repetition(3) or board.is_fifty_moves()):
            return 0.5
    raise Rejected("unverified_or_nonterminal")


def quiet(board):
    """Conservative cheap heuristic, NOT SEE or an assertion of quiescence."""
    if board.is_check():
        return False
    promos = board.pieces(chess.PAWN, board.turn) & (chess.BB_RANK_7 if board.turn else chess.BB_RANK_2)
    if promos and any(m.promotion for m in board.generate_legal_moves(from_mask=int(promos))):
        return False
    for m in board.generate_legal_captures():
        victim = board.piece_type_at(m.to_square) or chess.PAWN
        if (VALUE[victim] > VALUE[board.piece_type_at(m.from_square)]
                or not board.is_attacked_by(not board.turn, m.to_square)):
            return False
    return True


@dataclass
class Record:
    game_id: str
    source: str
    label: float
    keys: set
    samples: list
    setup: str = ""
    book_path: tuple = ()


def extract(game, source, book_plies, family_plies, seed, per_game):
    if game.errors:
        raise Rejected("invalid_pgn")
    try:
        start = game.board()
    except ValueError:
        raise Rejected("invalid_setup") from None
    if type(start) is not chess.Board or start.chess960 or not start.is_valid():
        raise Rejected("invalid_or_nonstandard_setup")
    moves = list(game.mainline_moves())
    if not moves or any(not m for m in moves):
        raise Rejected("empty_game_or_null_move")
    try:
        book = int(game.headers.get("BookPly", book_plies))
    except (TypeError, ValueError):
        raise Rejected("bad_book_ply") from None
    if book < 0 or book > 512:
        raise Rejected("bad_book_ply")
    key = digest(start.epd(), [m.uci() for m in moves])
    b = start.copy()
    candidates = []
    book_path = []
    last_noisy = 0
    for ply, move in enumerate(moves, 1):
        if b.outcome() is not None:
            raise Rejected("continued_after_game_over")
        if move not in b.legal_moves:
            raise Rejected("illegal_move")
        noisy = b.is_capture(move) or bool(move.promotion)
        b.push(move)
        if ply <= max(book, family_plies):
            book_path.append(position_key(b))
        if b.is_check() or noisy:
            last_noisy = ply
        if ply <= max(12, book, family_plies) or ply == len(moves) or ply - last_noisy < 2:
            continue
        if quiet(b):
            fen = b.fen()
            candidates.append((digest(seed, key, ply), ply, fen))
    label = white_label(game, b)
    # Random-priority (but repeatable) thinning; never use outcome, White vs
    # Black, engine score or source to select positions. Samples separated by 6 ply.
    chosen = []
    for _, ply, fen in sorted(candidates):
        if all(abs(ply - p) >= 6 for p, _ in chosen):
            chosen.append((ply, fen))
        if len(chosen) >= per_game:
            break
    return Record(key, source, label, opening_keys(start, moves, book, family_plies),
                  [fen for _, fen in chosen],
                  position_key(start) if start.epd() != chess.Board().epd() else "", tuple(book_path))


def assign(records, seed):
    """Connected alias sets keep transposed openings and reversed legs together."""
    links = {}

    def root(x):
        links.setdefault(x, x)
        while links[x] != x:
            links[x] = links[links[x]]
            x = links[x]
        return x

    for rec in records:
        roots = sorted(set(root(k) for k in rec.keys))
        for v in roots[1:]:
            links[v] = roots[0]
    members = defaultdict(set)
    for k in links:
        members[root(k)].add(k)
    family = {k: digest(sorted(keys)) for keys in members.values() for k in keys}
    assignments = {}
    for r in records:
        group = family[next(iter(r.keys))]
        u = int(digest("split", seed, group)[:8], 16) / 2**32
        assignments[r.game_id] = (group, "train" if u < .7 else "validation" if u < .85 else "test")
    return assignments


def deduplicate(records, plan, seed):
    games = {r.game_id: r for r in records}
    by_fen = defaultdict(list)
    for rec in records:
        for fen in rec.samples:
            by_fen[position_key(chess.Board(fen))].append((rec.game_id, fen))
    rows, cross = [], 0
    for fen_key, obs in by_fen.items():
        if len({plan[gid][1] for gid, _ in obs}) > 1:
            cross += 1
            continue  # Neither train nor held-out gets a cross-split FEN or mirror.
        # One vote per independent game (not repeated moves). Winner chosen by a
        # seeded, outcome-blind priority: an ambiguous label is not forced to draw.
        game_ids = {gid for gid, _ in obs}
        winner = min(game_ids, key=lambda g: digest("dedup", seed, g, fen_key))
        fen = min(f for g, f in obs if g == winner)
        rec = games[winner]
        group, split = plan[winner]
        rows.append(dict(fen=fen, outcome=rec.label, game_id=winner,
                         opening_group=group, split=split, source=rec.source))
    rows.sort(key=lambda r: (r["split"], r["opening_group"], r["game_id"], r["fen"]))
    return rows, cross


def write_json(path, obj):
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def build(manifest_path, out, seed=1, per_game=12, family_plies=4):
    if per_game < 1 or family_plies < 1:
        raise ValueError("per_game and family_plies must be positive")
    spec = json.loads(manifest_path.read_text())
    inputs, counts, games = [], Counter(), {}
    for item in spec["inputs"]:
        source = item["source"]
        if source not in SOURCES or not item.get("provenance"):
            raise ValueError("each input requires an allowed source and provenance description")
        path = (manifest_path.parent / item["path"]).resolve()
        if file_sha(path) != item["sha256"]:
            raise ValueError(f"input digest mismatch: {path.name}")
        inputs.append({**item, "path": Path(item["path"]).name})
        with path.open(encoding="utf-8-sig") as stream:
            while game := chess.pgn.read_game(stream, Visitor=RecordBuilder):
                counts[source, "read"] += 1
                try:
                    rec = extract(game, source, item.get("book_plies", 0), family_plies, seed, per_game)
                except Rejected as err:
                    counts[source, str(err)] += 1
                    continue
                if rec.game_id in games:
                    prev = games[rec.game_id]
                    if rec.source != prev.source or rec.label != prev.label:
                        raise ValueError(f"conflicting source or result for duplicate game {rec.game_id}")
                    prev.keys.update(rec.keys)
                    counts[source, "duplicate_game"] += 1
                else:
                    games[rec.game_id] = rec
                    counts[source, "verified_games"] += 1
    records = list(games.values())
    # A PGN with a nonorthodox starting FEN may represent the same opening as
    # one that included the book moves. Connect it even at an intermediate ply.
    setups = {r.setup for r in records if r.setup}
    for r in records:
        r.keys.update(setups.intersection(r.book_path))
    plan = assign(records, seed)
    rows, cross = deduplicate(records, plan, seed)
    out.mkdir(parents=True, exist_ok=True)
    dataset = out / "dataset.jsonl"
    with dataset.open("w", encoding="utf-8", newline="\n") as f:
        for r in rows:
            print(json.dumps(r, sort_keys=True, separators=(",", ":")), file=f)
    stats = {}
    for s in SOURCES:
        stats[s] = {}
        for split in SPLITS:
            part = [r for r in rows if r["split"] == split and r["source"] == s]
            stats[s][split] = dict(rows=len(part), games=len({r["game_id"] for r in part}),
                                   groups=len({r["opening_group"] for r in part}),
                                   white_result_counts=dict(Counter(str(r["outcome"]) for r in part)))
    meta = dict(schema=1, seed=seed, family_plies=family_plies, per_game=per_game,
                dataset_sha256=file_sha(dataset), inputs=inputs, stats=stats,
                rejections_and_counts={s: {k: v for (src, k), v in sorted(counts.items()) if src == s}
                                       for s in SOURCES}, cross_split_fens_removed=cross,
                sampled_occurrences=sum(len(r.samples) for r in records), unique_rows=len(rows))
    write_json(out/"summary.json", meta)
    write_json(out/"opening-keys.json", sorted({k for r in records for k in r.keys}))
    return meta


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--manifest", required=True, type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--per-game", type=int, default=12)
    p.add_argument("--family-plies", type=int, default=4)
    a = p.parse_args()
    print(json.dumps(build(a.manifest, a.out, a.seed, a.per_game, a.family_plies), indent=2))


if __name__ == "__main__":
    main()
