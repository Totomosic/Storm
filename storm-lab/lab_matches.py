"""Deterministic paired UCI matches, raw node accounting and partial results.

Imported by the job runner. The opening book and JSON snapshots are local; no
network, generated commands, external execution arguments, or outcome adjudication.
Python-chess provides UCI protocol parsing/legality.
"""
import hashlib
import json
import math
import pathlib
import random
import statistics
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
if (HERE / "vendor").is_dir():
    sys.path.insert(0, str(HERE / "vendor"))
import chess
import chess.engine
import chess.pgn


def _write_json(path, value):
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8") as f:
        json.dump(value, f, indent=2, allow_nan=False)
        f.write("\n")
    temp.replace(path)


SUITES = {
    "standard": ("openings.json", "openings", "Standard opening book"),
    "imbalanced": ("imbalanced.json", "positions", "Curated imbalanced openings"),
}


def _load_suite(suite):
    if not isinstance(suite, str) or suite not in SUITES:
        raise ValueError("unknown opening suite")
    filename, field, label = SUITES[suite]
    blob = (HERE / filename).read_bytes()
    document = json.loads(blob)
    rows = document[field]
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty or invalid opening suite")
    if suite == "imbalanced" and document.get("id") != "imbalanced":
        raise ValueError("invalid curated suite id")
    identifiers = [r["id"] for r in rows]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("duplicate opening identifier in suite")
    return rows, hashlib.sha256(blob).hexdigest(), label


def suite_catalog():
    """Expose the actual local dataset inventory (not a hardcoded capacity)."""
    result = []
    for suite in SUITES:
        rows, sha, label = _load_suite(suite)
        result.append(dict(id=suite, label=label, count=len(rows), sha256=sha,
                           max_pairs=min(32, len(rows))))
    return result


def _opening_metadata(row):
    name = row.get("name")
    if not name:
        board = chess.Board()
        moves = [chess.Move.from_uci(m) for m in row["moves"][:4]]
        sample = board.variation_san(moves)
        name = (row.get("eco", "") + " · " + sample).strip(" ·")
    return dict(id=row["id"], name=name, fen=row["fen"],
                moves=list(row["moves"]), tags=list(row.get("tags", [])),
                notes=row.get("notes", ""), reference=row.get("reference"),
                eco=row.get("eco", ""))


def opening_selection(seed, pairs, suite="standard"):
    book, sha, _ = _load_suite(suite)
    if type(seed) is not int or not 0 <= seed <= 2147483647:
        raise ValueError("invalid opening seed")
    if type(pairs) is not int or not 1 <= pairs <= len(book):
        raise ValueError("invalid opening pair count for suite")
    rows = random.Random(seed).sample(book, pairs)
    for row in rows:
        board = opening_board(row)
        if board.fen() != row["fen"] or not board.is_valid() or board.outcome():
            raise ValueError("opening book integrity error: " + row["id"])
    return [dict(row, **_opening_metadata(row)) for row in rows], sha


def opening_board(row):
    board = chess.Board()
    for move in row["moves"]:
        board.push_uci(move)
    return board


def _percent(ratio):
    return None if ratio is None else 100.0 * ratio


def _nps(nodes, ms):
    return nodes * 1000.0 / ms if ms > 0 else None


def _change(base, candidate):
    return (candidate / base - 1) * 100 if base and candidate is not None else None


def _empty_metrics():
    return dict(nodes=0, engine_time_ms=0.0, timed_moves=0,
                moves=0, wall_time_ms=0.0, nps=None)


def _account(metrics, info, wall_elapsed):
    metrics["moves"] += 1
    metrics["wall_time_ms"] += wall_elapsed * 1000.0
    nodes = info.get("nodes")
    seconds = info.get("time")
    # Only sum matched node/time samples. Unknown or zero-clock samples are
    # skipped, not converted to artificial NPS; coverage is exposed.
    if isinstance(nodes, int) and nodes >= 0 and isinstance(seconds, (int, float)) and seconds > 0:
        metrics["nodes"] += nodes
        metrics["engine_time_ms"] += seconds * 1000.0
        metrics["timed_moves"] += 1
    metrics["nps"] = _nps(metrics["nodes"], metrics["engine_time_ms"])


def _aggregate(rows, key):
    out = _empty_metrics()
    for name in ("nodes", "engine_time_ms", "timed_moves", "moves", "wall_time_ms"):
        out[name] = sum(g[key][name] for g in rows)
    out["nps"] = _nps(out["nodes"], out["engine_time_ms"])
    return out


def _score_counts(games):
    return (
        sum(g["score"] == 1.0 for g in games),
        sum(g["score"] == .5 for g in games),
        sum(g["score"] == 0.0 for g in games),
        sum(g["score"] is None for g in games),
    )


def _paired_stats(games, seed):
    grouped = {}
    for game in games:
        grouped.setdefault(game["pair_index"], []).append(game)
    completed = [g for g in grouped.values()
                 if len(g) == 2 and len({x["candidate_color"] for x in g}) == 2
                 and all(x["score"] is not None for x in g)]
    means = [sum(x["score"] for x in g) / 2 for g in completed]
    if not means:
        return 0, None, None
    mean = 100 * statistics.mean(means)
    # Single opening pair cannot estimate sampling variation.
    ci = None
    if len(means) > 1:
        rng = random.Random(seed)
        values = sorted(sum(rng.choices(means, k=len(means))) * 100 / len(means)
                        for _ in range(4000))
        ci = [values[100], values[3899]]
    return len(means), mean, ci


def summarize_control(time_ms, pairs, games, seed):
    w, d, l, u = _score_counts(games)
    points = w + .5 * d
    n = len(games)
    decided = n - u
    pb, ps, ci = _paired_stats(games, seed ^ time_ms)
    b, c = _aggregate(games, "baseline"), _aggregate(games, "candidate")
    # Overall score is only published if every played game is decided and
    # belongs to a balanced, completed color pair. Partial decided score,
    # pair-subset score, and bounds are separately identified.
    score = _percent(points / n) if n and u == 0 and pb * 2 == n else None
    return dict(time_ms=time_ms, planned_games=pairs * 2,
                completed_games=n, wins=w, draws=d, losses=l, unfinished=u,
                score_pct=score, decided_score_pct=_percent(points / decided) if decided else None,
                score_lower_pct=_percent(points / n) if n else None,
                score_upper_pct=_percent((points + u) / n) if n else None,
                complete_pairs=pb, paired_score_pct=ps, paired_ci95_pct=ci,
                baseline_nps=b["nps"], candidate_nps=c["nps"],
                nps_change_pct=_change(b["nps"], c["nps"]),
                baseline=b, candidate=c, games=games)


def _engine_process(path):
    # Required production filesystem/process sandbox (configured by service).
    from lab_exec import engine_command, engine_env
    return engine_command(path), engine_env()


def _open_engine(path, hash_mb):
    command, env = _engine_process(path)
    engine = chess.engine.SimpleEngine.popen_uci(command, env=env, timeout=10)
    try:
        values = {"Threads": 1, "Hash": hash_mb, "Skill Level": 20, "Use NNUE": False}
        supported = {name: value for name, value in values.items() if name in engine.options}
        # A Storm engine must advertise these two controls; don't silently
        # run an uncontrolled experimental binary.
        if "Threads" not in supported or "Hash" not in supported:
            raise RuntimeError("engine lacks Threads or Hash UCI option")
        engine.configure(supported)
        engine.ping()
        return engine
    except BaseException:
        engine.close()
        raise


def _close_engine(engine):
    try:
        engine.quit()
    except Exception:
        engine.close()


def _result(board):
    # Only actual terminal board rules, plus traditional match adjudication
    # when 3-fold or 50-move draw claim is immediately available.
    outcome = board.outcome(claim_draw=False)
    if outcome is not None:
        return outcome.result(), outcome.termination.name.lower()
    if board.is_repetition(3):
        return "1/2-1/2", "threefold"
    if board.is_fifty_moves():
        return "1/2-1/2", "fifty_move"
    return None, None


def play_game(base, candidate, opening, pair_index, candidate_white, time_ms, config,
              cancelled, progress):
    board = opening_board(opening)
    starting_ply = board.ply()
    pgn = chess.pgn.Game.from_board(board)  # retain opening moves/history
    pgn.headers["Event"] = "Storm Lab"
    pgn.headers["Round"] = str(pair_index + 1) + (".W" if candidate_white else ".B")
    pgn.headers["White"] = "Candidate" if candidate_white else "Baseline"
    pgn.headers["Black"] = "Baseline" if candidate_white else "Candidate"
    pgn.headers["TimeControl"] = str(time_ms / 1000.0) + " per move"
    pgn.headers["OpeningId"] = opening["id"]
    pgn.headers["Opening"] = _opening_metadata(opening)["name"]
    pgn.headers["OpeningSuite"] = config.get("suite", "standard")
    if opening.get("eco"):
        pgn.headers["ECO"] = opening["eco"]
    node = pgn.end()
    metrics = [_empty_metrics(), _empty_metrics()]
    engines = []
    result, termination = "*", "ply_cap"
    try:
        for path in (base, candidate):
            if cancelled():
                return None, None
            engines.append(_open_engine(path, config["hash_mb"]))
        while True:
            if cancelled():
                termination = "cancelled"
                break
            r, cause = _result(board)
            if r:
                result, termination = r, cause
                break
            ply_count = board.ply() - starting_ply
            if ply_count >= config["max_plies"]:
                break
            side = int(board.turn == candidate_white)
            start = time.monotonic()
            # python-chess supplies the requested UCI movetime; timeout bound
            # is used only for malfunctioning engines, never outcome scoring.
            ans = engines[side].play(board, chess.engine.Limit(time=time_ms / 1000.0),
                                     info=chess.engine.INFO_BASIC | chess.engine.INFO_SCORE)
            wall = time.monotonic() - start
            if ans.move not in board.legal_moves:
                raise RuntimeError("engine returned an illegal move at " + board.fen())
            _account(metrics[side], ans.info, wall)
            board.push(ans.move)
            node = node.add_main_variation(ans.move)
            sc = ans.info.get("score")
            # Never label interrupted aspiration bounds as exact PGN evals.
            if sc is not None and not ans.info.get("upperbound") and not ans.info.get("lowerbound"):
                node.set_eval(sc, ans.info.get("depth"))
            if ply_count % 10 == 0:
                progress(ply_count + 1)
    finally:
        for engine in engines:
            _close_engine(engine)
    pgn.headers["Result"] = result
    pgn.headers["Termination"] = termination
    score = None
    if result == "1/2-1/2":
        score = .5
    elif result in ("1-0", "0-1"):
        score = float((result == "1-0") == candidate_white)
    row = dict(opening_id=opening["id"], opening_name=_opening_metadata(opening)["name"],
               suite=config.get("suite", "standard"), pair_index=pair_index, time_ms=time_ms,
               candidate_color="white" if candidate_white else "black", result=result,
               score=score, termination=termination, plies=board.ply() - starting_ply,
               baseline=metrics[0], candidate=metrics[1])
    return row, pgn


def benchmark_roots(base, candidate, openings, config, cancelled, report):
    """Independent common-root fixed-node throughput, not match speed.

    Reuse each engine with distinct game IDs (ucinewgame). Opposite order on
    alternating roots, fresh search tables, task worker's inherited CPU limits.
    Report engine-clock NPS (same roots and nominal node caps but search trees
    can still differ).
    """
    roots = openings[:min(8, len(openings))]
    budget = 100000
    out = dict(nodes=budget, planned_roots=len(roots), roots=0, samples=[],
               baseline_nps=None, candidate_nps=None, nps_change_pct=None,
               baseline=_empty_metrics(), candidate=_empty_metrics())
    engines = []
    try:
        if cancelled():
            return out
        for path in (base, candidate):
            engines.append(_open_engine(path, config["hash_mb"]))
        for idx, opening in enumerate(roots):
            row = dict(opening_id=opening["id"], opening_name=_opening_metadata(opening)["name"],
                       baseline=_empty_metrics(),
                       candidate=_empty_metrics())
            board = opening_board(opening)
            for side in ((0, 1) if idx % 2 == 0 else (1, 0)):
                if cancelled():
                    return out
                started = time.monotonic()
                inf = engines[side].analyse(board, chess.engine.Limit(nodes=budget),
                                            game=object(), info=chess.engine.INFO_BASIC)
                _account(row["candidate" if side else "baseline"], inf,
                         time.monotonic() - started)
            out["samples"].append(row)
            out["roots"] = len(out["samples"])
            for key in ("baseline", "candidate"):
                out[key] = _aggregate(out["samples"], key)
                out[key + "_nps"] = out[key]["nps"]
            out["nps_change_pct"] = _change(out["baseline_nps"], out["candidate_nps"])
            report(idx + 1, len(roots))
    finally:
        for engine in engines:
            _close_engine(engine)
    return out


def run_matches(base: str, candidate: str, config: dict, output_dir: pathlib.Path,
                report, cancelled):
    """Run all deterministic pairs; caller serializes and isolates job process.

    Progress callback receives dicts; cancelled() is polled before each game,
    each move and each speed sample. A timed-out/crashed engine raises, leaving
    completed PGNs + results JSON intact rather than scoring a fabricated loss.
    """
    output_dir = pathlib.Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    times = config["times_ms"]
    pairs = config["pairs"]
    seed = config["seed"]
    suite = config.get("suite", "standard")
    openings, book_sha = opening_selection(seed, pairs, suite)
    config = dict(config, suite=suite)
    total = len(times) * pairs * 2
    game_rows = {t: [] for t in times}
    results = dict(schema_version=1, status="running", completed_games=0,
                   total_games=total, seed=seed, opening_sha256=book_sha,
                   suite=suite, suite_label=SUITES[suite][2],
                   opening_ids=[x["id"] for x in openings],
                   selected_openings=[_opening_metadata(x) for x in openings], config=config,
                   controls=[], benchmark=None)
    results_path = output_dir / "results.json"
    pgn_path = output_dir / "matches.pgn"

    def save():
        results["controls"] = [summarize_control(t, pairs, game_rows[t], seed) for t in times]
        results["completed_games"] = sum(len(x) for x in game_rows.values())
        _write_json(results_path, results)

    def event(message, **kwargs):
        report(dict(kind="progress", message=message, total_games=total,
                    completed_games=results["completed_games"], **kwargs))

    save()
    pgn_path.touch()
    try:
        results["benchmark"] = benchmark_roots(
            base, candidate, openings, config, cancelled,
            lambda n, k: event("Fixed-node speed benchmark", phase="benchmark",
                               benchmark_roots=n, benchmark_total_roots=k))
        save()
        # Interleave time controls by opening pair. The same openings and
        # color ordering are used at every control.
        with pgn_path.open("a", encoding="utf-8") as pg:
            for index, op in enumerate(openings):
                for t in times:
                    for c_white in ((True, False) if index % 2 == 0 else (False, True)):
                        if cancelled():
                            break
                        color = "white" if c_white else "black"
                        game, pgn = play_game(
                            base, candidate, op, index, c_white, t, config, cancelled,
                            lambda n: event("Playing %d ms: pair %d, candidate %s" % (t, index + 1, color),
                                            phase="match", time_ms=t, pair_index=index,
                                            candidate_color=color, current_game_plies=n))
                        if game is None:
                            break
                        pg.write(str(pgn) + "\n\n")
                        pg.flush()
                        game_rows[t].append(game)
                        save()
                        event("Finished %d ms game" % t, phase="match", time_ms=t,
                              pair_index=index, candidate_color=color,
                              current_game_plies=game["plies"], result=game["result"])
                    if cancelled():
                        break
                if cancelled():
                    break
        results["status"] = "cancelled" if cancelled() else "complete"
        save()
        return results
    except BaseException:
        results["status"] = "error"
        save()
        raise
