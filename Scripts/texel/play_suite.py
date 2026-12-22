"""Play the SAME frozen openings at 100, 500 and 1000 ms/move, with per-game checkpoints. Linux."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import hashlib
import io
import json
import math
import os
from pathlib import Path
import random
import statistics
import tempfile

import chess
import chess.pgn
import paired_match as match

TC = (100, 500, 1000)


def file_sha(p):
    with Path(p).open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()


def binary(obj):return (json.dumps(obj,sort_keys=True,separators=(',',':'),allow_nan=False)+'\n').encode()
def sha(data):return hashlib.sha256(data).hexdigest()


def atomic(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.new-', delete=False) as f:
        temp=Path(f.name); f.write(data); f.flush(); os.fsync(f.fileno())
    os.replace(temp,path)


def require(ok,reason):
    if not ok:raise ValueError(reason)


def verify_game(pgn,stats,root,white,max_plies,*,tc=None,cpu=None,hash_mb=None):
    f=io.StringIO(pgn); g=chess.pgn.read_game(f)
    require(g is not None and not g.errors and chess.pgn.read_game(f) is None,'bad PGN')
    require(g.board().fen()==chess.STARTING_FEN and stats['candidate_white'] is white,'start/seat mismatch')
    require(g.headers['White']==('candidate' if white else 'baseline') and g.headers['Black']==('baseline' if white else 'candidate'),'wrong colours')
    if tc is not None:
        for label,want in (('MoveTimeMs',tc),('EngineCPU',cpu),('HashMiB',hash_mb),('ThreadsPerEngine',1),('MaxPostBookPly',max_plies),('UciGoLimit',f'go movetime {tc}')):
            require(g.headers.get(label)==str(want),'recorded UCI control differs: '+label)
    moves=list(g.mainline_moves());book=root['moves'];board=g.board()
    require([m.uci() for m in moves[:len(book)]]==book and 0<=len(moves)-len(book)<=max_plies,'root or length mismatch')
    for i,m in enumerate(moves):
        require(m in board.legal_moves and not board.outcome(),'illegal move or game continued after ending')
        board.push(m)
    o=board.outcome(claim_draw=True)
    score=None if not o else .5 if o.winner is None else float(o.winner==white)
    require((o is not None or len(moves)==len(book)+max_plies) and stats['score']==score,'unfinished game wrongly scored')
    require(stats['result']==g.headers['Result']==(o.result() if o else '*') and stats['termination']==g.headers['Termination']==(o.termination.name.lower() if o else 'ply_cap'),'terminal record disagrees')
    for field in ('nodes','engine_ms'):
        v=stats[field];require(isinstance(v,list) and len(v)==2 and all(isinstance(x,(int,float)) and math.isfinite(x) and x>=0 for x in v),'invalid engine work')


def combined(groups,seed):
    slots=[v for g in groups for v in g]
    complete=[statistics.mean(g) for g in groups if len(g)==6 and None not in g]
    p=slots.count(1)+slots.count(.5)*.5;tot=len(slots);c=slots.count(None)
    ci=None
    if len(complete)>1:
        rng=random.Random(seed); vals=sorted(statistics.mean(rng.choices(complete,k=len(complete))) for _ in range(4000))
        ci=[vals[100],vals[3899]]
    return dict(wins=slots.count(1),draws=slots.count(.5),losses=slots.count(0),caps=c,games=tot,
                score_bounds=[p/tot,(p+c)/tot] if tot else None,complete_six_game_openings=len(complete),
                score_complete_openings=statistics.mean(complete) if complete else None,
                complete_opening_bootstrap_ci95=ci,
                note='Descriptive whole-opening bootstrap: all six games at a common opening stay together; capped games are not draws.')


def run_suite(baseline,candidate,selection,out,cpus,*,max_plies=240,hash_mb=16,seed=192307,stop_file=None):
    require(len(cpus)==3 and len(set(cpus))==3 and set(cpus)<=os.sched_getaffinity(0),'three different permitted Linux CPUs required')
    require(max_plies>=1 and hash_mb>=1,'invalid resource/budget')
    sel=json.loads(selection.read_bytes());roots=sel['openings']
    require(isinstance(roots,list) and roots and len(set(r['id'] for r in roots))==len(roots),'duplicated or missing opening IDs')
    groups=set(); exits=set()
    for r in roots:
        board=chess.Board();require(4<=len(r['moves'])<=80,'unsupported book length')
        for i,m in enumerate(r['moves']):
            board.push_uci(m)
            if i==3:group=match.position_key(board)
        key=match.position_key(board)
        require(not board.outcome(claim_draw=True) and group==r['opening_group'] and group not in groups and key not in exits,'duplicate or misidentified group/exit')
        groups.add(group);exits.add(key)
    out.mkdir(exist_ok=True,parents=True)
    with (out/'run.lock').open('a') as l:
        fcntl.flock(l,fcntl.LOCK_EX|fcntl.LOCK_NB)
        plan=dict(baseline_sha256=file_sha(baseline),candidate_sha256=file_sha(candidate),selected_openings_sha256=file_sha(selection),
                  harness_sha256=file_sha(__file__),game_runner_sha256=file_sha(match.__file__),
                  time_controls_ms=list(TC),cpus=list(cpus),hash_mb=hash_mb,threads_per_engine=1,
                  max_post_opening_plies=max_plies,seed=seed,openings=roots)
        raw=binary(plan);planfile=out/'plan.json'
        if planfile.exists():require(planfile.read_bytes()==raw,'existing suite is pinned to a different plan')
        else:atomic(planfile,raw)
        plan_id=sha(raw)
        def series(tc,cpu):
            os.sched_setaffinity(0,{cpu});folder=out/f'{tc}ms';folder.mkdir(exist_ok=True)
            pairs=[];all_pgn=[]
            for i,r in enumerate(roots):
                if stop_file and stop_file.exists():raise RuntimeError('collection owner requested stop')
                row=[]
                for white in ((True,False) if i%2==0 else (False,True)):
                    dest=folder/f'opening-{i:03d}-candidate-{"white" if white else "black"}.json'
                    if dest.exists():
                        record=json.loads(dest.read_bytes())
                    else:
                        game,stats=match.play(baseline,candidate,r,white,None,max_plies,hash_mb,movetime_ms=tc,cpu=cpu)
                        pgn=str(game)+'\n\n';verify_game(pgn,stats,r,white,max_plies,tc=tc,cpu=cpu,hash_mb=hash_mb)
                        record=dict(plan_sha256=plan_id,tc=tc,index=i,id=r['id'],pgn=pgn,stats=stats)
                        record['content_sha256']=sha(binary(record));atomic(dest,binary(record))
                    digest=record.pop('content_sha256')
                    require(digest==sha(binary(record)) and (record['plan_sha256'],record['tc'],record['index'],record['id'])==(plan_id,tc,i,r['id']),'corrupt or misplaced game checkpoint')
                    verify_game(record['pgn'],record['stats'],r,white,max_plies,tc=tc,cpu=cpu,hash_mb=hash_mb)
                    all_pgn.append(record['pgn']);row.append(record['stats'])
                pairs.append((r['id'],row))
                atomic(folder/'progress.json',binary(dict(complete_pairs=i+1,total_pairs=len(roots))))
            atomic(folder/'matches.pgn',''.join(all_pgn).encode())
            s=match.summarize(pairs,seed);atomic(folder/'results.json',binary(dict(summary=s,pairs=pairs)))
            return pairs,s
        with ThreadPoolExecutor(max_workers=3) as pool:
            work=[pool.submit(series,t,c) for t,c in zip(TC,cpus)]
            finished=[f.result() for f in work]
        grouped=[[g['score'] for pair,_ in finished for g in pair[i][1]] for i in range(len(roots))]
        result=dict(plan_sha256=plan_id,per_tc={str(t):s for t,(_,s) in zip(TC,finished)},over_all_controls=combined(grouped,seed))
        atomic(out/'summary.json',binary(result));return result


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for k in ('baseline','candidate','selection','out-dir'):p.add_argument('--'+k,type=Path,required=True)
    p.add_argument('--cpus',nargs=3,type=int,required=True,metavar=('FAST','MEDIUM','SLOW'))
    p.add_argument('--max-plies',type=int,default=240);p.add_argument('--hash-mb',type=int,default=16)
    p.add_argument('--seed',type=int,default=192307);p.add_argument('--stop-file',type=Path)
    a=p.parse_args();r=run_suite(a.baseline,a.candidate,a.selection,a.out_dir,a.cpus,max_plies=a.max_plies,hash_mb=a.hash_mb,seed=a.seed,stop_file=a.stop_file)
    print(json.dumps(r['over_all_controls'],sort_keys=True))

if __name__=='__main__':main()
