#!/usr/bin/env python3
"""Freeze an outcome-blind, independently continued opening pool; select one ordered match book.

Selection examines only positions and provenance, never fitted weights, predicted scores,
testing labels or match outcomes. It occurs once before the first match at any time limit.
"""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import random
import sqlite3
import shutil
import tempfile

import chess
import chess.engine

from paired_match import position_key

SF_SHA = "0f83d24cc46d2c66c60f16001af5444873bc112b7d028594513426894c12da19"
# Original development menu in White's coordinates; no imports of an opening book.
FIRST = "e2e4 d2d4 c2c4 g1f3 g2g3 b2b3 b1c3 f2f4".split()
REPLY = FIRST + "d2d3 e2e3 c2c3 b2b4".split()
SECOND = "e2e4 d2d4 c2c4 g1f3 b1c3 b2b3 g2g3 d2d3 e2e3 c2c3 f1g2 c1b2 f1c4 f1b5 c1g5 c1f4 f1e2 c1d2".split()


def sha(path):
    h=hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda:f.read(1<<20),b""):h.update(chunk)
    return h.hexdigest()


def immutable(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent,mode="w",delete=False) as f:
        tmp=Path(f.name)
        try:
            json.dump(obj,f,indent=2,sort_keys=True);f.write("\n");f.flush();os.fsync(f.fileno())
            os.link(tmp,path) # atomic, fail if existing book
        finally:tmp.unlink(missing_ok=True)


def both(k):
    return (k,chess.Board(k+" 0 1").mirror().epd())


def keys(row):
    b=chess.Board()
    if not isinstance(row.get("moves"),list) or not 4<=len(row["moves"])<=80:
        raise ValueError("invalid opening length")
    for p,u in enumerate(row['moves'],1):
        m=b.parse_uci(u)
        if not m:raise ValueError("null opening move")
        b.push(m)
        if p==4:fam=position_key(b)
    root=position_key(b)
    if b.outcome(claim_draw=True):raise ValueError("terminal match root")
    if row.get('opening_group',fam)!=fam or row.get('fen',b.fen())!=b.fen():
        raise ValueError("opening identity disagrees with replay")
    return fam,root


def snapshot(directory,candidates):
    ds=directory.resolve(); summary=json.loads((ds/"summary.json").read_bytes())
    aliases=ds/"opening-keys.json"; ash=sha(aliases)
    if summary.get("opening_keys_sha256",ash)!=ash:raise ValueError("opening alias SHA mismatch")
    blocked = set(json.loads(aliases.read_bytes())) & candidates
    lookup={v:k for k in candidates for v in both(k)}
    # Match both orientations of each candidate only. Published v1 FEN already
    # uses legal EP; normalize EP explicitly for robustness to phantom targets.
    n=0; h=hashlib.sha256()
    with (ds/"dataset.jsonl").open("rb") as f:
        for line in f:
            n+=1; h.update(line); fen=json.loads(line)["fen"]
            pos=" ".join(fen.split()[:4])
            if not pos.endswith(" -"):pos=chess.Board(fen).epd()
            if pos in lookup:blocked.add(lookup[pos])
    if n!=summary["unique_rows"] or h.hexdigest()!=summary["dataset_sha256"]:
        raise ValueError("snapshot count or file digest mismatch")
    return blocked,dict(rows=n,dataset_sha256=h.hexdigest(),opening_keys_sha256=ash,
                        summary_sha256=sha(ds/"summary.json"),manifest_hashes=[r["sha256"] for r in summary.get("manifests",[])])


def raw_excludes(a):
    held=set(); files={}
    for p in a.generation_plan:
        plan=json.loads(p.read_bytes());files[p.name+":"+sha(p)[:12]]=sha(p)
        for row in plan["roots"]:
            f,r=keys(row)
            if row["root_key"]!=r or row["family"]!=f:raise ValueError("invalid generation plan")
            held.update((f,r))
    for p in a.match_plan:
        files[p.name+":"+sha(p)[:12]]=sha(p)
        for row in json.loads(p.read_bytes())["openings"]:
            held.update(keys(row))
    return held,files


def db_check(path,candidates,required_manifests):
    # Read-only snapshot transaction; never lock out or modify the canonical writer.
    db=sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)
    try:
        db.execute("BEGIN")
        known={k for (k,) in db.execute("SELECT sha FROM manifests")}
        if not set(required_manifests)<=known:raise ValueError("DB does not contain published input manifests")
        block=set(); audit={}
        for table in ("aliases","paths","setups","excluded_open","excluded_pos"):
            h=hashlib.sha256();n=0
            # Candidate-independent ordered SHA identifies each exact reserve set
            # without exposing source outcomes or depending on WAL file digests.
            for (k,) in db.execute(f"SELECT DISTINCT k FROM {table} ORDER BY k"):
                h.update(k.encode()+b"\n");n+=1
                if k in candidates:block.add(k)
            audit[table]=dict(distinct_keys=n,sha256=h.hexdigest())
        hit=[]
        for k in sorted(candidates):
            if db.execute("SELECT 1 FROM obs WHERE pos=? LIMIT 1",(k,)).fetchone():
                hit.append(k)
        block.update(hit)
        audit["obs_candidate_hits"]=dict(count=len(hit),sha256=hashlib.sha256("\n".join(hit).encode()).hexdigest())
        audit["canonical_manifests_sha256"]=hashlib.sha256("\n".join(sorted(known)).encode()).hexdigest()
        return block,audit
    finally:db.close()


def families(seed):
    rng=random.Random(seed); buckets=defaultdict(list);seen=set()
    def legal(b,menu):
        for u in menu:
            m=chess.Move.from_uci(u)
            if not b.turn:m=chess.Move(chess.square_mirror(m.from_square),chess.square_mirror(m.to_square))
            if m in b.legal_moves:yield m
    def walk(b,line):
        if len(line)==4:
            key=position_key(b)
            if key not in seen:
                seen.add(key);buckets[tuple(line[:2])].append((key,line))
            return
        menu=FIRST if not line else REPLY if len(line)==1 else SECOND
        for m in list(legal(b,menu)):
            b.push(m); walk(b,line+[m.uci()]); b.pop()
    walk(chess.Board(),[])
    groups=sorted(buckets);rng.shuffle(groups)
    for group in groups:rng.shuffle(buckets[group])
    rows=[]
    while groups:
        for group in groups:
            if buckets[group]:rows.append(buckets[group].pop())
        groups=[g for g in groups if buckets[g]]
    return rows


def freeze(a):
    if a.output.exists():raise ValueError("immutable pool path already exists")
    if sha(a.reference)!=SF_SHA:raise ValueError("unrecognized independent Stockfish reference")
    forbidden,extra=raw_excludes(a)
    candidates=[r for r in families(a.seed) if r[0] not in forbidden]
    # Cheap alias prefilter; full raw/normalized checks below after reference continuation.
    for ds in [*a.snapshot,*a.pilot]:
        used=set(json.loads((ds/"opening-keys.json").read_bytes()))
        candidates=[r for r in candidates if r[0] not in used]
    accepted=[]; roots=set()
    cmd=["taskset","-c",str(a.cpu),str(a.reference.resolve())] if a.cpu is not None else str(a.reference.resolve())
    with chess.engine.SimpleEngine.popen_uci(cmd,timeout=30) as sf:
        sf.configure({"Threads":1,"Hash":16})
        for i,(f,line) in enumerate(candidates):
            b=chess.Board()
            for u in line:b.push_uci(u)
            # A new game token clears prior search state (including TT) at each prefix.
            token=i+1; sanity=sf.analyse(b,chess.engine.Limit(nodes=12000),game=token)
            cp=sanity["score"].white().score()
            if cp is None or abs(cp)>85:continue
            moves=list(line)
            for _ in range(12):
                if b.outcome(claim_draw=True):break
                m=sf.play(b,chess.engine.Limit(nodes=5000),game=token).move
                if not m or m not in b.legal_moves:raise ValueError("invalid reference continuation")
                b.push(m);moves.append(m.uci())
            if len(moves)!=16 or b.outcome(claim_draw=True) or b.is_check():continue
            r=position_key(b)
            if r in forbidden or r in roots:continue
            cp=sf.analyse(b,chess.engine.Limit(nodes=15000),game=token)["score"].white().score()
            if cp is None or abs(cp)>65:continue
            roots.add(r)
            accepted.append(dict(id="hold-"+hashlib.sha256((" ".join(moves)).encode()).hexdigest()[:12],
                                 moves=moves,opening_group=f,fen=b.fen()))
            if len(accepted)==a.size:break
    cand={k for row in accepted for k in keys(row)}
    reserves=[];block=set(forbidden)
    for kind,paths in [("preview",a.snapshot),("pilot",a.pilot)]:
        for ds in paths:
            hit,proof=snapshot(ds,cand);block|=hit;reserves.append(dict(kind=kind,**proof))
    hit,audit=db_check(a.db,cand,[m for r in reserves for m in r["manifest_hashes"]]);block|=hit
    selected=[r for r in accepted if not (set(keys(r))&block)]
    if len(selected)<24:raise ValueError("too few independently eligible roots; do not relax checks after seeing outcomes")
    immutable(a.output,dict(version=1,kind="immutable_match_pool",seed=a.seed,openings=selected,
                            requested_pool=a.size,validated_before_filter=len(accepted),family_plies=4,
                            reserve_snapshot_proofs=reserves,reserve_plan_hashes=extra,database_proof=audit,
                            reference_sha256=SF_SHA,reference="Stockfish 19, Threads=1 Hash=16, new game at each prefix; no Storm or fitted model",
                            predeclared_method="Seeded round-robin over two-ply repertoire buckets; unique 4-ply families; reference abs White CP <=85 at 12k nodes after four plies; 12 best continuations at 5k nodes per ply; no check/terminal and abs White CP <=65 at 15k nodes at root. Take first requested count before final exclusion; no match outcomes consulted.",
                            select_rule="Take first 24 remaining entries in fixed pool order after final alias/sample/DB checks, no adaptive replacements.",
                            limitation="Disjoint from known aliases and sampled positions; FEN-only source games cannot reveal unrecorded prehistory."))
    print(f"frozen {len(selected)} / {len(accepted)} roots, SHA-256 {sha(a.output)}")


def select(a):
    if a.output.exists():raise ValueError("immutable selected plan already exists")
    if sha(a.pool)!=a.pool_sha:raise ValueError("unexpected preregistered pool digest")
    spec=json.loads(a.pool.read_bytes())
    if spec.get("kind")!="immutable_match_pool" or spec.get("family_plies")!=4:raise ValueError("unrecognized pool")
    rows=spec["openings"]; assoc=[keys(r) for r in rows]
    if len({r["id"] for r in rows})!=len(rows) or any(len(set(t))!=len(rows) for t in zip(*assoc)):
        raise ValueError("duplicate family, root, or identifier")
    candidates={k for pair in assoc for k in pair}
    blocked,proof=snapshot(a.snapshot,candidates)
    hit,audit=db_check(a.db,candidates,proof["manifest_hashes"]);blocked|=hit
    eligible=[r for r,pair in zip(rows,assoc) if not set(pair)&blocked]
    if len(eligible)<a.pairs:raise ValueError(f"{len(eligible)} eligible; refuse to replace or waive exclusions")
    selected=eligible[:a.pairs]
    immutable(a.output,dict(version=1,kind="locked_ordered_match",pool_sha256=a.pool_sha,seed=spec["seed"],
                            eligible=len(eligible),pool_size=len(rows),family_plies=4,openings=selected,
                            scope="Same ordered roots at all controls; immutable after first selection, no outcome-driven replacement.",
                            snapshot=proof,database_proof=audit))
    print(f"selected {len(selected)} / {len(eligible)} eligible roots, SHA-256 {sha(a.output)}")


def main():
    p=argparse.ArgumentParser(description=__doc__);sp=p.add_subparsers(dest="mode",required=True)
    f=sp.add_parser("freeze");f.set_defaults(func=freeze)
    for k in ("pilot","snapshot","match-plan","generation-plan"):
        f.add_argument("--"+k,type=Path,action="append",required=True)
    f.add_argument("--reference",type=Path,required=True);f.add_argument("--size",type=int,default=144)
    f.add_argument("--seed",type=int,default=687341);f.add_argument("--cpu",type=int)
    s=sp.add_parser("select");s.set_defaults(func=select)
    s.add_argument("--pool",type=Path,required=True);s.add_argument("--pool-sha",required=True)
    s.add_argument("--snapshot",type=Path,required=True);s.add_argument("--pairs",type=int,default=24)
    for tool in (s,f):
        tool.add_argument("--db",type=Path,required=True);tool.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    if getattr(a,"pairs",24)<1 or getattr(a,"size",144)<24:p.error("positive counts, pool at least 24")
    # The collector garbage-collects superseded publication directories. Hold
    # immutable inodes from ONE resolved snapshot over the entire operation.
    a.output.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=a.output.parent,prefix=".reserve-") as temp:
        def pin(ds,tag):
            src=ds.resolve(strict=True);dest=Path(temp)/tag;dest.mkdir()
            for filename in ("summary.json","opening-keys.json","dataset.jsonl"):
                try:os.link(src/filename,dest/filename)
                except OSError as e:
                    import errno
                    if e.errno != errno.EXDEV:raise
                    shutil.copyfile(src/filename,dest/filename)
            return dest
        if a.mode=="freeze":
            a.snapshot=[pin(ds,f"sn{i}") for i,ds in enumerate(a.snapshot)]
            a.pilot=[pin(ds,f"pilot{i}") for i,ds in enumerate(a.pilot)]
        else:a.snapshot=pin(a.snapshot,"frozen")
        a.func(a)


if __name__=="__main__":main()
