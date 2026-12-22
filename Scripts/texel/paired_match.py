#!/usr/bin/env python3
"""Paired fixed-node or fixed-movetime Storm match. Usage: python paired_match.py --help.

Tuning loss is not Elo. Use a predeclared, separate book and compare the
exported candidate to the same build recipe without candidate weights.
"""
import argparse
import hashlib
import json
import os
import platform
from pathlib import Path
import random
import statistics
import time

import chess
import chess.engine
import chess.pgn


def position_key(board):
    return min(board.epd(), board.mirror().epd())  # same identity used by data.py


def read_openings(path, forbidden, family_plies=4):
    text = json.loads(path.read_text())
    rows = text.get("openings", []) if isinstance(text, dict) else text
    if not isinstance(rows, list) or not rows:
        raise ValueError("An opening book must contain a nonempty 'openings' list.")
    eligible, seen, groups = [], set(), set()
    for row in rows:
        moves = row.get("moves")
        if not isinstance(moves, list) or not family_plies <= len(moves) <= 80:
            raise ValueError("Opening entries need a full family prefix and at most 80 legal UCI plies from the orthodox start.")
        b = chess.Board()
        for ply, uci in enumerate(moves):
            if not b.push_uci(uci):raise ValueError("null opening move")
            if ply + 1 == family_plies:
                group = position_key(b)
        root = position_key(b)
        if row.get("fen") and chess.Board(row['fen']).epd() != b.epd():
            raise ValueError("Opening move list and declared FEN disagree.")
        if root in seen or group in groups or root in forbidden or group in forbidden or b.outcome(claim_draw=True):
            continue
        seen.add(root)
        groups.add(group)
        eligible.append((row, group))
    return eligible


def limit_for(nodes, movetime_ms):
    if (nodes is None) == (movetime_ms is None):
        raise ValueError("select exactly one of nodes or movetime_ms")
    if nodes is not None:
        if nodes <= 0:raise ValueError("nodes must be positive")
        return chess.engine.Limit(nodes=nodes)
    if movetime_ms not in (100,500,1000):raise ValueError("movetime must be 100, 500, or 1000 ms")
    return chess.engine.Limit(time=movetime_ms/1000)


def play(path_base, path_cand, root, candidate_white, nodes=None, plies=240, hash_mb=16, *, movetime_ms=None, cpu=None):
    start_game=time.monotonic_ns()
    limit=limit_for(nodes,movetime_ms)
    if plies <= 0 or hash_mb <= 0:raise ValueError("positive ply cap and hash size required")
    if cpu is not None and (not hasattr(os,"sched_getaffinity") or cpu not in os.sched_getaffinity(0)):
        raise ValueError("CPU not permitted by current affinity")
    def command(path):
        return ["taskset","-c",str(cpu),str(path.resolve())] if cpu is not None else str(path.resolve())
    board = chess.Board()
    game = chess.pgn.Game()
    node = game
    for move in root['moves']:
        uci = board.parse_uci(move)
        if not uci:raise ValueError('null opening move')
        board.push(uci); node = node.add_variation(uci)
    game.headers.update({"Event":"Storm classical paired match", "Round":str(root.get("id","?")),
                         "White":"candidate" if candidate_white else "baseline",
                         "Black":"baseline" if candidate_white else "candidate",
                         "TimeControl":"-"})
    if movetime_ms is None:game.headers["NodeLimit"]=str(nodes)
    else:
        # Fractional fixed movetime per move is not a PGN game-clock schedule.
        game.headers["TimeControl"]="?"
        game.headers["MoveTimeMs"]=str(movetime_ms)
    game.headers["UciGoLimit"]=f"go nodes {nodes}" if nodes is not None else f"go movetime {movetime_ms}"
    game.headers["HashMiB"]=str(hash_mb)
    game.headers["ThreadsPerEngine"]="1"
    game.headers["MaxPostBookPly"]=str(plies)
    if cpu is not None:game.headers["EngineCPU"]=str(cpu)
    individual_ms=[[],[]]
    side_nodes = [0, 0]; side_ms = [0., 0.]
    # Fresh engine processes per game: neither transposition tables nor
    # learning from the first color can contaminate the second.
    with chess.engine.SimpleEngine.popen_uci(command(path_base), timeout=15) as base, chess.engine.SimpleEngine.popen_uci(command(path_cand), timeout=15) as cand:
        engines = [base, cand]
        for e in engines:
            if 'Threads' not in e.options or 'Hash' not in e.options:raise ValueError("Missing required UCI Threads/Hash.")
            e.configure({'Threads':1, 'Hash':hash_mb})
        for e in engines:e.ping()
        for _ in range(plies):
            if board.outcome(claim_draw=True):break
            idx = int(board.turn == candidate_white)
            start = time.perf_counter_ns()
            res = engines[idx].play(board, limit, info=chess.engine.INFO_BASIC)
            if res.move not in board.legal_moves:raise ValueError("Invalid engine move; aborting without assigning a score.")
            ms = (time.perf_counter_ns()-start)/1e6; count = res.info.get('nodes')
            individual_ms[idx].append(round(ms,3))
            side_ms[idx] += ms
            if isinstance(count,int) and count>=0:side_nodes[idx] += count
            board.push(res.move);node=node.add_variation(res.move)
    outcome = board.outcome(claim_draw=True)
    result = outcome.result() if outcome else '*'
    score = None if not outcome else .5 if outcome.winner is None else float(outcome.winner == candidate_white)
    game.headers['Result'] = result
    game.headers['Termination'] = outcome.termination.name.lower() if outcome else 'ply_cap'
    return game,dict(score=score, result=result, termination=game.headers['Termination'],
                     nodes=side_nodes, engine_ms=side_ms, move_wall_ms=individual_ms,
                     node_counts_complete=nodes is not None, movetime_ms=movetime_ms,
                     game_wall_ms=round((time.monotonic_ns()-start_game)/1e6,3),
                     timing_note="Seat order [baseline,candidate]; wall around each UCI play request. Movetime nodes cover only reported depths, not necessarily final work.",
                     post_book_plies=sum(map(len,individual_ms)),candidate_white=candidate_white)


def summarize(pairs, seed):
    games=[g for _,row in pairs for g in row]
    scores=[g['score'] for g in games]
    full=[statistics.mean(g['score'] for g in row) for _,row in pairs if len(row)==2 and all(g['score'] is not None for g in row)]
    interval=None
    if len(full)>1:
        rng=random.Random(seed); boot=sorted(statistics.mean(rng.choices(full,k=len(full))) for _ in range(4000))
        interval=[boot[100],boot[3899]]
    wins,draws,losses,cap=[scores.count(x) for x in (1,.5,0,None)]
    points=wins+.5*draws
    # Same host, two engines; summed nodes / summed go-to-bestmove wall time, not a
    # common-position throughput benchmark (the games may diverge).
    rate=[]
    complete_nodes=all(g.get('node_counts_complete',True) for g in games)
    for ix in (0,1):
        nodes=sum(g.get('nodes',[0,0])[ix] for g in games)
        ms=sum(g.get('engine_ms',[0,0])[ix] for g in games)
        rate.append(1000*nodes/ms if ms > 0 and complete_nodes else None)
    nps=dict(complete_node_counts=complete_nodes,baseline=rate[0],candidate=rate[1],percent_change=(rate[1]/rate[0]-1)*100 if all(rate) else None)
    timing={}
    for ix,label in enumerate(("baseline","candidate")):
        elapsed=[ms for g in games for ms in g.get("move_wall_ms",[[],[]])[ix]]
        if elapsed:
            ordered=sorted(elapsed)
            timing[label]=dict(moves=len(elapsed),total_seconds=sum(elapsed)/1000.,
                               median_ms=statistics.median(elapsed),p90_ms=ordered[(9*len(ordered)-1)//10])
    return dict(game_nps=nps,move_wall_timing=timing,total_game_wall_seconds=sum(g.get("game_wall_ms",0.) for g in games)/1000.,
                games=len(games), wins=wins,draws=draws,losses=losses,caps=cap, complete_pairs=len(full),
                paired_score=statistics.mean(full) if full else None, paired_ci95=interval,
                score_over_all=None if cap or not games else points/len(games),
                score_bounds=[points/len(games),(points+cap)/len(games)] if games else None,
                note='Opening-pair bootstrap over decided pairs only; caps are not draws. No Elo claim.')


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('baseline','candidate','book','out-dir'):p.add_argument('--'+name,type=Path,required=True)
    p.add_argument('--exclude',type=Path,help='JSON list of canonical four-field FENs: excluded opening families, book roots and sample positions.')
    p.add_argument('--exclude-positions',type=Path,help='Training pipeline dataset.jsonl: exclude all observed positions or their color mirrors as roots/families.')
    p.add_argument('--family-plies',type=int,default=4,help='Must match the family boundary used by data.py (default 4).')
    p.add_argument('--pairs',type=int,default=12)
    tc=p.add_mutually_exclusive_group()
    tc.add_argument('--nodes',type=int,help='fixed nodes/move; default 4000 unless --movetime-ms')
    tc.add_argument('--movetime-ms',type=int,choices=(100,500,1000),help='fixed UCI go movetime per move, not game clocks')
    p.add_argument('--cpu',type=int,help='pin both engines to the same permitted Linux logical CPU')
    p.add_argument('--frozen-order',action='store_true',help='require the entire preselected book, in order; fail instead of replacing excluded roots')
    p.add_argument('--max-plies',type=int,default=240);p.add_argument('--hash-mb',type=int,default=16);p.add_argument('--seed',type=int,default=192307)
    a=p.parse_args()
    if a.nodes is None and a.movetime_ms is None:a.nodes=4000
    if min(a.pairs,4000 if a.nodes is None else a.nodes,a.max_plies,a.hash_mb)<1:p.error("Run parameters must be positive")
    forbid=json.loads(a.exclude.read_text()) if a.exclude else []
    if not isinstance(forbid,list) or any(not isinstance(s,str) for s in forbid):p.error("Exclude file must be a list of canonical four-field FENs")
    forbid=set(forbid)
    if a.exclude_positions:
        with a.exclude_positions.open() as f:
            for line in f:
                forbid.add(position_key(chess.Board(json.loads(line)['fen'])))
    if not 1 <= a.family_plies <= 80:p.error('Expected family boundary in [1,80].')
    eligible=read_openings(a.book,forbid,a.family_plies)
    if len(eligible)<a.pairs:p.error(f"Only {len(eligible)} eligible unique opening groups (need {a.pairs}). Supply a different book or reduce --pairs.")
    if a.frozen_order:
        spec=json.loads(a.book.read_text()); declared=spec["openings"] if isinstance(spec,dict) else spec
        if len(declared)!=a.pairs or len(eligible)!=a.pairs:p.error("frozen book changed/excluded: no replacements allowed")
        selection=eligible
    else:selection=random.Random(a.seed).sample(eligible,a.pairs)
    out=a.out_dir;out.mkdir(parents=True,exist_ok=True)
    if any((out/f).exists() for f in ('matches.pgn','results.json','plan.json')):p.error('Use a fresh output directory to avoid overwriting an earlier run.')
    plan=dict(baseline_sha256=sha(a.baseline),candidate_sha256=sha(a.candidate),book_sha256=sha(a.book),
              exclusion_sha256=sha(a.exclude) if a.exclude else None,exclusion_positions_sha256=sha(a.exclude_positions) if a.exclude_positions else None,nodes=a.nodes,seed=a.seed,
              movetime_ms=a.movetime_ms,uci_go=f"go movetime {a.movetime_ms}" if a.movetime_ms else f"go nodes {a.nodes}",
              cpu=a.cpu,architecture=platform.machine(),kernel=platform.release(),
              parent_cpu_affinity=sorted(os.sched_getaffinity(0)) if hasattr(os,"sched_getaffinity") else None,
              hardware_note="Games run sequentially on this host; --cpu pins both processes to the same logical CPU, not exclusive.",
              frozen_order=a.frozen_order,family_plies=a.family_plies,threads_per_engine=1,hash_mb=a.hash_mb,max_post_opening_plies=a.max_plies,
              openings=[dict(id=r.get('id'),moves=r['moves'],opening_group=g) for r,g in selection])
    (out/'plan.json').write_text(json.dumps(plan,indent=2)+'\n')
    pairs=[]
    with (out/'matches.pgn').open('x') as pgn:
        for i,(root,_group) in enumerate(selection):
            row=[]
            for white in ((True,False) if i%2==0 else (False,True)):
                g,stats=play(a.baseline,a.candidate,root,white,a.nodes,a.max_plies,a.hash_mb,movetime_ms=a.movetime_ms,cpu=a.cpu)
                pgn.write(str(g)+'\n\n');pgn.flush()
                row.append(stats)
            pairs.append((root.get('id'),row))
            summary=summarize(pairs,a.seed)
            tmp=out/'results.json.tmp';tmp.write_text(json.dumps(dict(summary=summary,pairs=pairs),indent=2)+'\n');tmp.replace(out/'results.json')
            print(f"{i+1}/{len(selection)} pairs; W/D/L {summary['wins']}/{summary['draws']}/{summary['losses']}, {summary['caps']} capped",flush=True)
    return 0


if __name__=='__main__':raise SystemExit(main())
