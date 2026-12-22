#!/usr/bin/env python3
"""Independent disk-backed audit of a published outcome-labelled Storm corpus.

Example:
  python3 Scripts/texel/audit_corpus.py --dataset NEW/dataset.jsonl \
    --exclude PILOT --opening-keys NEW/opening-keys.json --expected-rows 1000000 \
    --require-mixed --out audit.json

No generator/trainer imports. All FEN geometry, White-result classes and split
boundaries are checked independently. SQLite keeps exact normalized four-field
FEN text, not a probabilistic hash or RAM-sized set. Scratch is removed on exit.
PGN provenance, actual game results and quiet *history* require replay by the
upstream extractor: a FEN or an aggregate report cannot certify those facts.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

import chess

SPLITS = ("train", "validation", "test")
SOURCES = ("storm_selfplay", "strong_engine")
VALUES = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 100}
DDL = """
CREATE TABLE positions(pos TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE games(gid TEXT PRIMARY KEY,grp TEXT,part TEXT,src TEXT,y REAL,n INTEGER) WITHOUT ROWID;
CREATE TABLE families(grp TEXT PRIMARY KEY,part TEXT) WITHOUT ROWID;
CREATE TABLE banned_pos(pos TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE banned_game(gid TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE banned_group(grp TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE banned_alias(k TEXT PRIMARY KEY) WITHOUT ROWID;
"""

def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def identity(b):
    # Ignore clocks, retain turn and rights, ignore phantom EP targets; mirrors
    # are independently checked using the rank-reflection + colour-swap operation.
    return min(b.epd(en_passant="legal"), b.mirror().epd(en_passant="legal"))


def quiet(b):
    if b.is_check():
        return False
    pawn_rank = chess.BB_RANK_7 if b.turn else chess.BB_RANK_2
    if any(m.promotion for m in b.generate_legal_moves(from_mask=b.pieces_mask(chess.PAWN,b.turn) & pawn_rank)):
        return False
    for m in b.generate_legal_captures():
        victim = chess.PAWN if b.is_en_passant(m) else b.piece_type_at(m.to_square)
        if not b.attackers(not b.turn, m.to_square) or VALUES[victim] > VALUES[b.piece_type_at(m.from_square)]:
            return False
    return True


def metadata(row):
    for k in ("fen","game_id","opening_group","source","split"):
        require(isinstance(row.get(k), str) and row[k].strip(), f"missing/invalid {k}")
    src, part, y = row["source"],row["split"],row.get("outcome")
    require(src in SOURCES and part in SPLITS,"unknown source or split")
    require(type(y) in (float, int) and y in (0,.5,1), "not a final White result class")
    return row["game_id"],row["opening_group"],part,src,y


def board(fen):
    require(len(fen.split()) == 6,"six-field FEN required")
    b = chess.Board(fen)
    require(b.is_valid(),"invalid board")
    return b


def rows(path, digest):
    with path.open("rb") as f:
        for ix, buf in enumerate(f,1):
            digest.update(buf)
            try:
                row = json.loads(buf)
                require(isinstance(row,dict), "JSON object required")
            except (ValueError,TypeError) as e:
                raise ValueError(f"{path.name}:{ix}: {e}") from e
            yield ix,row


def alias_keys(path):
    values = json.loads(path.read_text())
    require(isinstance(values,list) and all(isinstance(k,str) and k for k in values), "invalid opening aliases")
    return values


def exclude(db,directory):
    summary=json.loads((directory/"summary.json").read_text())
    digest=hashlib.sha256()
    n=0
    with db:
        for n,row in rows(directory/"dataset.jsonl",digest):
            gid,grp,*_ = metadata(row)
            k=identity(board(row["fen"]))
            db.execute("INSERT OR IGNORE INTO banned_pos VALUES(?)",(k,))
            db.execute("INSERT OR IGNORE INTO banned_game VALUES(?)",(gid,))
            db.execute("INSERT OR IGNORE INTO banned_group VALUES(?)",(grp,))
        require(n == summary["unique_rows"] and digest.hexdigest() == summary["dataset_sha256"],
                "excluded corpus size or digest mismatch")
        alias_path=directory/"opening-keys.json"
        if "opening_keys_sha256" in summary:
            require(hashlib.sha256(alias_path.read_bytes()).hexdigest() == summary["opening_keys_sha256"],
                    "excluded opening alias digest mismatch")
        keys=alias_keys(alias_path)
        db.executemany("INSERT OR IGNORE INTO banned_alias VALUES(?)",((k,) for k in keys))
    return {"rows":n, "sha256":digest.hexdigest(),"opening_aliases":len(keys)}


def exclude_match(db,path):
    spec=json.loads(path.read_text())
    family=spec.get("family_plies",4)
    require(isinstance(family,int) and 1<=family<=80 and spec.get("openings"),"invalid reserved match plan")
    aliases=set()
    for op in spec["openings"]:
        b=chess.Board()
        moves=op["moves"]
        require(isinstance(moves,list) and family<=len(moves)<=80,"invalid reserved match opening")
        for i,m in enumerate(moves,1):
            move=b.parse_uci(m)
            require(bool(move),"null move in reserved match opening")
            b.push(move)
            if i==family:
                prefix=identity(b)
                require(prefix==op["opening_group"],"reserved match group does not match replay")
                aliases.add(prefix)
        aliases.add(identity(b))
    with db:
        for table in ("banned_alias","banned_pos"):
            db.executemany(f"INSERT OR IGNORE INTO {table} VALUES(?)",((k,) for k in aliases))
    return {"sha256":hashlib.sha256(path.read_bytes()).hexdigest(),"family_and_root_keys":len(aliases)}


def describe(db,part,src):
    cond="WHERE part=? AND src=?"
    args=part,src
    n,g,maxg,g2,inv=db.execute(
        f"SELECT sum(n),count(*),max(n),sum(n*n),sum(1.0/n) FROM games {cond}",args).fetchone()
    if not g:
        return {"rows":0,"games":0,"opening_groups":0}
    query=f"(SELECT grp,sum(n) AS n,count(*) AS g FROM games {cond} GROUP BY grp)"
    c,maxc,maxcg,o2,gc2=db.execute(f"SELECT count(*),max(n),max(g),sum(n*n),sum(g*g) FROM {query}",args).fetchone()
    classes={str(float(y)):{"games":cnt,"rows":total} for y,cnt,total in
              db.execute(f"SELECT y,count(*),sum(n) FROM games {cond} GROUP BY y",args)}
    return {"rows":n,"games":g,"opening_groups":c,"white_outcome_counts":classes,
            "max_rows_per_game":maxg,"max_rows_per_opening_group":maxc,
            "largest_game_row_share":maxg/n,"largest_group_row_share":maxc/n,
            "largest_group_game_share":maxcg/g,"effective_games_by_row_mass":n*n/g2,
            "effective_groups_by_row_mass":n*n/o2,"effective_groups_by_game_mass":g*g/gc2,
            "effective_positions_by_game_balanced_weights":g*g/inv}


def audit(dataset, *, scratch=None, excludes=(), match_plans=(), opening_keys=None, expected_rows=None,
          expected_sha=None, require_mixed=False, min_rows=1, min_source_share=0., summary=None, progress=0):
    require(min_rows>=1 and 0<=min_source_share<=.5, "invalid minimum size or per-source share")
    t=time.monotonic()
    with tempfile.TemporaryDirectory(dir=scratch,prefix="storm-corpus-audit-") as tmp:
        store=Path(tmp)/"checks.sqlite3"
        db=sqlite3.connect(store)
        try:
            db.execute("PRAGMA journal_mode=OFF") # disposable, never used to certify after a crash
            db.execute("PRAGMA synchronous=OFF")
            db.execute("PRAGMA cache_size=-32768")
            db.execute("PRAGMA temp_store=FILE")
            db.executescript(DDL)
            baseline=[exclude(db,Path(d)) for d in excludes]
            matches=[exclude_match(db,Path(plan)) for plan in match_plans]
            if opening_keys:
                keys=alias_keys(opening_keys)
                for k in keys:
                    require(not db.execute("SELECT 1 FROM banned_alias WHERE k=?",(k,)).fetchone(),
                            "published opening alias overlaps an excluded corpus")
            digest=hashlib.sha256()
            stm=Counter(); n=0
            for ix,row in rows(dataset,digest):
                try:
                    gid,grp,part,src,y=metadata(row)
                    b=board(row["fen"])
                    require(quiet(b),"not quiet under the static filtering rule")
                    # Terminal draws requiring historical repetitions cannot be established from FEN alone.
                    require(not (b.is_insufficient_material() or b.is_stalemate() or b.is_seventyfive_moves()),
                            "terminal board included")
                    pos=identity(b)
                    if baseline or matches:
                        require(not db.execute("SELECT 1 FROM banned_pos WHERE pos=?",(pos,)).fetchone(),
                                "position or its mirror overlaps an excluded corpus")
                        require(not db.execute("SELECT 1 FROM banned_game WHERE gid=?",(gid,)).fetchone(),
                                "game ID overlaps an excluded corpus")
                        require(not db.execute("SELECT 1 FROM banned_group WHERE grp=?",(grp,)).fetchone(),
                                "opening group ID overlaps an excluded corpus")
                    c=db.execute("INSERT OR IGNORE INTO positions VALUES(?)",(pos,))
                    require(c.rowcount == 1,"duplicate normalized position or colour mirror")
                    cur=db.execute("""INSERT INTO games VALUES(?,?,?,?,?,1)
                       ON CONFLICT(gid) DO UPDATE SET n=n+1
                       WHERE grp=excluded.grp AND part=excluded.part AND src=excluded.src AND y=excluded.y""",
                       (gid,grp,part,src,y))
                    require(cur.rowcount == 1,"split/source/group/outcome changes inside a game")
                    cur=db.execute("""INSERT INTO families VALUES(?,?) ON CONFLICT(grp)
                                  DO UPDATE SET part=excluded.part WHERE part=excluded.part""",(grp,part))
                    require(cur.rowcount == 1,"opening group appears in different splits")
                    stm[part,src,"white" if b.turn else "black"]+=1
                    n=ix
                except (ValueError,KeyError,TypeError) as exc:
                    raise ValueError(f"{dataset.name}:{ix}: {exc}") from exc
                if ix%10000==0:
                    db.commit()
                if progress and ix%progress==0:
                    print(f"audited {ix:,} FENs in {time.monotonic()-t:.1f}s",file=sys.stderr,flush=True)
            db.commit()
            require(n>=min_rows,f"expected at least {min_rows} rows, got {n}")
            require(expected_rows is None or n==expected_rows,f"expected {expected_rows} rows, got {n}")
            require(expected_sha is None or digest.hexdigest()==expected_sha,"dataset SHA256 mismatch")
            db.execute("CREATE INDEX summary_groups ON games(part,src,grp)")
            by_split={p:{s:describe(db,p,s) for s in SOURCES} for p in SPLITS}
            for p,by_source in by_split.items():
                require(sum(q["rows"] for q in by_source.values())>0,f"empty {p} split")
                if require_mixed:
                    require(all(q["rows"] for q in by_source.values()), f"{p} split is missing a source")
                for s,rep in by_source.items():
                    rep["side_to_move"]={side:stm[p,s,side] for side in ("white","black")}
            shares={s:sum(by_split[p][s]["rows"] for p in SPLITS)/n for s in SOURCES}
            require(min(shares.values())>=min_source_share, f"source shares {shares} fall below required floor")
            if summary:
                frozen=json.loads(summary.read_text())
                require(frozen["dataset_sha256"]==digest.hexdigest() and frozen["unique_rows"]==n,
                        "published summary count or digest mismatch")
                if opening_keys and "opening_keys_sha256" in frozen:
                    require(hashlib.sha256(opening_keys.read_bytes()).hexdigest()==frozen["opening_keys_sha256"],
                            "published opening-keys digest mismatch")
                for s in SOURCES:
                    for p in SPLITS:
                        checked=by_split[p][s]
                        supplied=frozen["stats"][s][p]
                        for field, ours in (("rows","rows"),("games","games"),("groups","opening_groups")):
                            require(supplied[field]==checked[ours], f"published summary {s}/{p}/{field} mismatch")
                        by_class={k:v["rows"] for k,v in checked.get("white_outcome_counts",{}).items()}
                        require(supplied["white_result_counts"]==by_class, f"published label counts {s}/{p} mismatch")
            return {"accepted":True,"source_row_shares":shares,"published_summary_checked":bool(summary),"dataset_sha256":digest.hexdigest(),"rows":n,
                    "games":db.execute("select count(*) from games").fetchone()[0],
                    "opening_groups":db.execute("select count(*) from families").fetchone()[0],
                    "status":"all normalized FEN/mirror, declared game/group, and present-board quiet checks passed",
                    "prior_corpora":baseline,"reserved_match_plans":matches,"published_aliases_checked":len(keys) if opening_keys else None,
                    "by_split":by_split,"sqlite_bytes":store.stat().st_size,"seconds":round(time.monotonic()-t,3),
                    "effective_counts":"Kish 1/sum(share^2) concentration only, NOT counts of independent outcomes. "
                                       "Within source, training gives each game equal mass.",
                    "limits":"Checks declared game IDs/groups/results on published rows, not original PGN provenance, "
                             "preceding-ply quietness, alias derivation, or repeated-position draws. Audit PGN replay separately."}
        finally:
            db.close()


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dataset",type=Path,required=True)
    p.add_argument("--exclude",type=Path,action="append",default=[],help="previous published snapshot directory (repeatable)")
    p.add_argument("--exclude-match",action="append",type=Path,default=[],help="also reserve a paired-match plan's family and root positions")
    p.add_argument("--opening-keys",type=Path,help="current publication's retained opening aliases")
    p.add_argument("--expected-rows",type=int)
    p.add_argument("--min-rows",type=int,default=1)
    p.add_argument("--min-source-share",type=float,default=0.,help="minimum fraction of rows from EACH source")
    p.add_argument("--summary",type=Path,help="verify published summary digest, partition counts, groups and outcome classes")
    p.add_argument("--expected-sha",help="independently pinned dataset digest")
    p.add_argument("--require-mixed",action="store_true",help="require both sources in each partition")
    p.add_argument("--scratch",type=Path,help="directory for temporary SQLite store")
    p.add_argument("--progress",type=int,default=100000,help="print every N rows on stderr, 0 to disable")
    p.add_argument("--out",type=Path,help="write result to a new file; always prints JSON")
    a=p.parse_args()
    try:
        report=audit(a.dataset,scratch=a.scratch,excludes=a.exclude,match_plans=a.exclude_match,opening_keys=a.opening_keys,
                     expected_rows=a.expected_rows,expected_sha=a.expected_sha,require_mixed=a.require_mixed,
                     min_rows=a.min_rows,min_source_share=a.min_source_share,summary=a.summary,progress=a.progress)
        s=json.dumps(report,sort_keys=True,indent=2,allow_nan=False)+"\n"
        if a.out:
            with a.out.open("x") as f:f.write(s)
        print(s,end="")
    except (ValueError,KeyError,sqlite3.Error,OSError) as exc:
        p.exit(1,f"audit: {exc}\n")


if __name__=="__main__":
    main()
