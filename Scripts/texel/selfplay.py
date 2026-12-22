#!/usr/bin/env python3
"""Offline, hash-pinned Storm self-play with bounded, restartable local batches.

Provenance: supply an owner-authorized local PGN opening book ZIP. Games are
played to completion after its opening line; book labels are NEVER imported.
Use plan -> run -> export. Separate immutable plans/batches can be appended.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import ExitStack
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import queue
import random
import time
import zipfile

import chess
import chess.engine
import chess.pgn

from data import RecordBuilder, extract, position_key

REVISION = "52415e14c814377ab3f0011e3fd464ad78cf7374"
STORM_SHA = "906816e62c4d13ac724a213cc7776ca29a05099c150f1cc7c670c16691b08076"
BOOK_SHA = "7e1e9dd118b4bb97d8a8b5b8a790c86e21f8509d59a27d2883767d94477be02e"


def encoded(obj):
    return json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def file_sha(p):
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1<<20), b""):
            h.update(b)
    return h.hexdigest()


def check_hash(path, expected):
    if file_sha(path) != expected:
        raise ValueError(f"SHA-256 mismatch: {path}")


def atomic(path, obj):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as f:
        json.dump(obj, f, separators=(",", ":"), sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def excluded(a):
    forbidden = set()
    for path in a.exclude_keys:
        forbidden.update(json.loads(path.read_text()))
    for path in a.exclude_dataset:
        for line in path.open():
            forbidden.add(position_key(chess.Board(json.loads(line)["fen"])))
    for path in a.exclude_match:
        for r in json.loads(path.read_text())["openings"]:
            b = chess.Board()
            for i, move in enumerate(r["moves"], 1):
                b.push_uci(move)
                if i in (4,len(r["moves"])):
                    forbidden.add(position_key(b))
    # Earlier generation plans may reuse a family, never an opening root.
    for path in a.previous_plan:
        forbidden.update(r["root_key"] for r in json.loads(path.read_text())["roots"])
    return forbidden


def choose_roots(entries, forbidden, n, seed):
    """Stratified over 4-ply family; deterministic random choice within family."""
    rng = random.Random(seed)
    rng.shuffle(entries)
    groups, seen = defaultdict(list), set()
    for line, family, root in entries:
        if family in forbidden or root in forbidden or root in seen:
            continue
        seen.add(root)
        groups[family].append(dict(moves=line, family=family, root_key=root))
    if len(seen) < n:
        raise ValueError(f"need {n} roots, found {len(seen)} after exclusions")
    keys = sorted(groups)
    rng.shuffle(keys)
    result = []
    while len(result) < n:
        for k in keys:
            if groups[k]:
                result.append(groups[k].pop())
                if len(result) == n:
                    break
        keys = [k for k in keys if groups[k]]
    return result


def prepare(a):
    if a.roots < 1 or a.cap < 1 or min(a.nodes) < 1 or a.nodes[0] == a.nodes[1]:
        raise ValueError("use positive, non-identical side budgets and positive limits")
    if a.out.exists() and (a.out / "plan.json").exists():
        raise ValueError("immutable plan already exists; resume with run")
    check_hash(a.engine, a.engine_sha)
    check_hash(a.book, a.book_sha)
    with zipfile.ZipFile(a.book) as z:
        m = z.getinfo(a.member)
        if m.file_size > 128*1024*1024:
            raise ValueError("unexpectedly large opening book")
        book = z.read(m)
    # Read ONLY opening moves, not the displayed game outcome, player or date.
    entries = []
    f = io.StringIO(book.decode("utf-8-sig"))
    while (g := chess.pgn.read_game(f)) is not None:
        line = list(g.mainline_moves())
        if g.errors or g.board().fen() != chess.STARTING_FEN or len(line) < a.plies:
            continue
        b = chess.Board()
        for i, move in enumerate(line[:a.plies],1):
            b.push(move)
            if i == 4:
                family = position_key(b)
        if not b.is_valid() or b.outcome() or b.is_repetition(3):
            continue
        entries.append(([m.uci() for m in line[:a.plies]], family, position_key(b)))
    forbidden = excluded(a)
    available = len({root for _, family, root in entries if family not in forbidden and root not in forbidden})
    count = min(available, a.roots) if a.up_to_roots else a.roots
    if not count:
        raise ValueError("no unused eligible roots")
    roots = choose_roots(entries, forbidden, count, a.seed)
    cfg = dict(version=1, generation="Storm local two-seat self-play", engine_revision=a.revision,
               engine_sha256=a.engine_sha, book_sha256=a.book_sha, member=a.member,
               member_sha256=digest(book), book_source=a.book_source, rights=a.rights,
               python_chess=chess.__version__, seed=a.seed, nodes=a.nodes, threads=1, hash_mb=16,
               post_book_ply_cap=a.cap, book_plies=a.plies, family_plies=4,
               termination="board.outcome(), actual threefold/fifty, otherwise * at cap",
               sampler_per_game=a.per_game, sampler_seed=a.sampler_seed,
               sampler_sha256=file_sha(Path(__file__).with_name("data.py")),
               excluded_keys=len(forbidden), total_eligible_distinct_roots=available,
               requested_roots=a.roots, select_up_to_available=a.up_to_roots,
               excluded_input_hashes={str(p):file_sha(p) for p in [*a.exclude_keys,*a.exclude_dataset,*a.exclude_match,*a.previous_plan]},
               roots=roots)
    a.out.mkdir(parents=True, exist_ok=True)
    atomic(a.out/"plan.json", cfg)
    print(f"{len(roots)} distinct roots, {len(set(r['family'] for r in roots))} opening families, {2*len(roots)} planned games", flush=True)


def terminal(b, post, cap):
    x = b.outcome()
    if x:
        return x.result(), x.termination.name.lower()
    if b.is_repetition(3):
        return "1/2-1/2", "threefold"
    if b.is_fifty_moves():
        return "1/2-1/2", "50_move"
    if post >= cap:
        return "*", "ply_cap"
    return None


def play(slot, executable, cfg, ph):
    then = time.monotonic()
    row = cfg["roots"][slot//2]
    budgets = list(cfg["nodes"][::1 if slot%2 == 0 else -1])
    b = chess.Board()
    g = chess.pgn.Game()
    n = g
    for u in row["moves"]:
        mv = b.parse_uci(u)
        b.push(mv); n = n.add_variation(mv)
    g.headers.update(dict(Event="Local Storm corpus generation", Site="local", Round=f"{slot//2+1}.{slot%2+1}",
                          White=f"Storm {cfg['engine_revision'][:7]} {budgets[0]} nodes",
                          Black=f"Storm {cfg['engine_revision'][:7]} {budgets[1]} nodes",
                          BookPly=str(len(row["moves"])), EngineSHA256=cfg["engine_sha256"], PlanSHA256=ph))
    post = 0
    with ExitStack() as stack:
        engines = [stack.enter_context(chess.engine.SimpleEngine.popen_uci(str(executable.resolve()),timeout=20)) for _ in range(2)]
        for e in engines:
            if any("nnue" in opt.lower() for opt in e.options) or e.id.get("name","").lower() != "storm":
                raise ValueError("expected classical-only Storm")
            e.configure({"Threads":1,"Hash":16})
        while not (outcome := terminal(b, post, cfg["post_book_ply_cap"])):
            seat = 0 if b.turn else 1
            mv = engines[seat].play(b,chess.engine.Limit(nodes=budgets[seat]),game=g).move
            if not mv or mv not in b.legal_moves:
                raise ValueError("illegal/missing UCI move; no training label")
            b.push(mv); n = n.add_variation(mv); post += 1
    result, reason = outcome
    g.headers.update(Result=result, Termination=reason)
    pgn = str(g)
    gid = digest(encoded([m.uci() for m in g.mainline_moves()]))
    q = 0
    if result != "*":
        # Reparse/replay the exact persisted PGN with the training collector.
        rec = extract(chess.pgn.read_game(io.StringIO(pgn),Visitor=RecordBuilder),"storm_selfplay",
                      cfg["book_plies"],4,cfg["sampler_seed"],cfg["sampler_per_game"])
        q = len(rec.samples); gid = rec.game_id
    return dict(slot=slot, plan_sha256=ph, pgn=pgn, game_id=gid, result=result, termination=reason,
                post_book_plies=post, quiet_before_global_dedup=q, wall_seconds=round(time.monotonic()-then,3))


def snapshot(rows):
    results = Counter(r["result"] for r in rows)
    unique = {r["game_id"]:r for r in rows if r["result"] != "*" and r["quiet_before_global_dedup"] > 0}
    return dict(attempted=len(rows), legally_finished=len(rows)-results["*"], capped=results["*"],
                unique_finished_with_samples=len(unique), results=dict(results),
                sampled_quiet_before_global_dedup=sum(r["quiet_before_global_dedup"] for r in unique.values()),
                terminations=dict(Counter(r["termination"] for r in rows)))


def recover(folder, ph, total):
    rows = {}
    for path in sorted(folder.glob("*.json")):
        env = json.loads(path.read_text()); r=env["record"]; slot=r["slot"]
        if (env["record_sha256"] != digest(encoded(r)) or r["plan_sha256"] != ph or
                not 0 <= slot < total or path.name != f"{slot:07}.json" or slot in rows):
            raise ValueError(f"invalid checkpoint {path}")
        rows[slot] = r
    return rows


def run(a):
    if not 1 <= a.workers <= 3 or a.max_games < 1:
        raise ValueError("workers must be 1..3 and --max-games must be positive")
    cfg = json.loads((a.out/"plan.json").read_text())
    ph = file_sha(a.out/"plan.json"); check_hash(a.engine,cfg["engine_sha256"])
    if cfg["python_chess"] != chess.__version__:
        raise ValueError("python-chess version differs from frozen plan")
    check_hash(Path(__file__).with_name("data.py"),cfg["sampler_sha256"])
    folder = a.out / "games"; folder.mkdir(exist_ok=True)
    with (a.out/"run.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        total=len(cfg["roots"])*2
        rows = recover(folder,ph,total)
        todo = [i for i in range(total) if i not in rows][:a.max_games]
        if not todo:
            print(json.dumps(snapshot(rows.values())));return
        cpus = a.cpus or sorted(os.sched_getaffinity(0))[:a.workers]
        if len(set(cpus)) != a.workers or not set(cpus)<=os.sched_getaffinity(0):
            raise ValueError("choose exactly one distinct permitted CPU per worker")
        poolids=queue.Queue()
        for cpu in cpus: poolids.put(cpu)
        def pin():
            os.sched_setaffinity(0,{poolids.get_nowait()})
        started=time.monotonic(); start_count=len(rows)
        def save_status(active):
            atomic(a.out/"status.json",dict(**snapshot(rows.values()), planned=total, plan_sha256=ph,
                    last_update_unix=int(time.time()), invocation_active=active, pid=os.getpid(),
                    cpus=cpus, max_games=a.max_games, saved_this_invocation=len(rows)-start_count,
                    elapsed_this_invocation_seconds=round(time.monotonic()-started,2)))
        save_status(True)
        try:
            with ThreadPoolExecutor(max_workers=a.workers,initializer=pin) as pool:
                pending={pool.submit(play,i,a.engine,cfg,ph):i for i in todo}
                try:
                    for fut in as_completed(pending):
                        r=fut.result(); slot=r["slot"]
                        atomic(folder/f"{slot:07}.json",dict(record=r,record_sha256=digest(encoded(r))))
                        rows[slot]=r; save_status(True)
                        if (len(rows)-start_count)%20==0: print(json.dumps(snapshot(rows.values())),flush=True)
                except BaseException:
                    for fut in pending: fut.cancel()
                    raise
        finally: save_status(False)
        print(json.dumps(snapshot(rows.values())),flush=True)


def export(a):
    cfg=json.loads((a.out/"plan.json").read_text()); ph=file_sha(a.out/"plan.json")
    rows=recover(a.out/"games",ph,len(cfg["roots"])*2)
    total=len(cfg["roots"])*2
    start_slot=getattr(a,"start_slot",0)
    stop_slot=getattr(a,"stop_slot",None)
    if stop_slot is None: stop_slot=total
    if not 0 <= start_slot < stop_slot <= total:
        raise ValueError("invalid [start-slot, stop-slot) range")
    rows={i:r for i,r in rows.items() if start_slot <= i < stop_slot}
    expected=stop_slot-start_slot
    if len(rows) != expected and not getattr(a,"partial",False):
        raise ValueError(f"only {len(rows)} of {expected} requested attempts checkpointed; use --partial for an explicit snapshot")
    manifest=getattr(a,"manifest",None)
    if manifest and manifest.exists():
        raise ValueError("choose a fresh manifest filename")
    seen=set(); written=0
    with a.pgn.open("x") as f:
        for slot,r in sorted(rows.items()):
            if r["result"] == "*" or not r["quiet_before_global_dedup"] or r["game_id"] in seen: continue
            seen.add(r["game_id"]); f.write(r["pgn"]+"\n\n");written+=1
    pgn_hash=file_sha(a.pgn)
    if manifest:
        manifest.parent.mkdir(parents=True,exist_ok=True)
        atomic(manifest,dict(inputs=[dict(source="storm_selfplay",
            path=os.path.relpath(a.pgn.resolve(),manifest.parent.resolve()),sha256=pgn_hash,
            provenance=f"Local two-seat Storm {cfg['engine_revision']} self-play with swapped {cfg['nodes']} node budgets; legally replayed outcomes only",
            book_plies=cfg["book_plies"],book_sha256=cfg["book_sha256"],
            engine_sha256=[cfg["engine_sha256"]],generation_plan_sha256=ph,verified_games=written,
            attempted=len(rows),slot_range=[start_slot,stop_slot],partial=len(rows) != expected)]))
    print(f"{written} verified distinct completed games; PGN SHA-256 {pgn_hash}")


def main():
    p=argparse.ArgumentParser(description=__doc__)
    sp=p.add_subparsers(dest="cmd",required=True)
    a=sp.add_parser("plan");a.set_defaults(func=prepare)
    a.add_argument("--out",required=True,type=Path);a.add_argument("--engine",required=True,type=Path)
    a.add_argument("--engine-sha",default=STORM_SHA);a.add_argument("--revision",default=REVISION)
    a.add_argument("--book",required=True,type=Path);a.add_argument("--book-sha",default=BOOK_SHA)
    a.add_argument("--member",default="8moves_v3.pgn");a.add_argument("--book-source",required=True)
    a.add_argument("--rights",required=True,help="provenance/permission for local use; not a license inference")
    a.add_argument("--roots",type=int,default=720);a.add_argument("--seed",type=int,default=552413)
    a.add_argument("--plies",type=int,choices=range(4,33),default=16)
    a.add_argument("--up-to-roots",action="store_true",help="explicitly permit a smaller batch if the opening archive is exhausted")
    a.add_argument("--nodes",nargs=2,type=int,default=[20000,12000]);a.add_argument("--cap",type=int,default=512)
    a.add_argument("--sampler-seed",type=int,default=1);a.add_argument("--per-game",type=int,default=24)
    for flag in ("exclude-keys","exclude-dataset","exclude-match","previous-plan"):
        a.add_argument("--"+flag,type=Path,action="append",default=[])
    a=sp.add_parser("run");a.set_defaults(func=run)
    a.add_argument("--out",required=True,type=Path);a.add_argument("--engine",required=True,type=Path)
    a.add_argument("--workers",type=int,default=3);a.add_argument("--max-games",type=int,required=True)
    a.add_argument("--cpus",type=int,nargs="+")
    a=sp.add_parser("export");a.set_defaults(func=export)
    a.add_argument("--out",required=True,type=Path);a.add_argument("--pgn",required=True,type=Path)
    a.add_argument("--start-slot",type=int,default=0,help="first slot in immutable export range")
    a.add_argument("--stop-slot",type=int,help="one past last slot; default entire frozen plan")
    a.add_argument("--partial",action="store_true",help="allow explicitly exporting an incomplete immutable snapshot")
    a.add_argument("--manifest",type=Path,help="optional fresh data.py source manifest")
    args=p.parse_args();args.func(args)


if __name__ == "__main__":
    main()
