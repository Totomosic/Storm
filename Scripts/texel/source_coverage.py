#!/usr/bin/env python3
"""Hash-pinned source coverage for a previously audited Storm Texel publication.

Index: --db file index --manifest FILE [--manifest FILE ...] --lock FILE
       --metadata-dir DIR. Fishtest requires the official archive locks and
       matching locally downloaded metadata. Local Storm inputs require a
       caller-approved, checked --storm-manifest FILE. Index only approved PGN
       chunks, never repeat positional extraction or filter games by result.
Report: --db file report --dataset FILE --audit FILE --out NEW.json

The report preserves existing splits, uses no predictions and does not train
or designate a blind holdout. Separate run/book assignments for genuinely
ambiguous duplicate games are reported, not silently attributed to one run.
"""
import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys

import chess
import chess.pgn


def check(ok,msg):
    if not ok:raise ValueError(msg)


def sha(path):
    with path.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()


class GameID(chess.pgn.BaseVisitor):
    """Minimal visitor: canonical initial EPD and mainline UCI; skip annotations/variations."""
    def begin_game(self):
        self.start=None
        self.moves=[]
    def visit_board(self,board):
        if self.start is None:
            check(type(board) is chess.Board and not board.chess960,"not standard chess")
            self.start=board.epd()
    def visit_move(self,board,move):
        self.moves.append(move.uci())
    def begin_variation(self):
        return chess.pgn.SKIP
    def result(self):
        check(self.start is not None,"missing initial board")
        return hashlib.sha256(json.dumps([self.start,self.moves],separators=(",",":")).encode()).hexdigest()


def connect(path):
    db=sqlite3.connect(path,timeout=120)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA cache_size=-16384")
    db.execute("PRAGMA temp_store=FILE")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS config(schema INTEGER,chess TEXT);
    CREATE TABLE IF NOT EXISTS chunks(sha TEXT PRIMARY KEY,src TEXT,run TEXT,book TEXT,raw_games INTEGER) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS origin(gid TEXT,src TEXT,run TEXT,book TEXT,
           PRIMARY KEY(gid,src,run,book)) WITHOUT ROWID;
    """)
    with db:
        cfg=db.execute("SELECT * FROM config").fetchone()
        if not cfg:db.execute("INSERT INTO config VALUES(1,?)",(chess.__version__,))
        else:check(cfg==(1,chess.__version__),"index version/python-chess mismatch")
    return db


def locks(paths):
    out={}
    for p in paths:
        for r in json.loads(p.read_text())["runs"]:
            ident=r["id"]
            check(re.fullmatch("[0-9a-f]{24}",ident) and re.fullmatch("[0-9a-f]{40}",r["revision"]),
                  "invalid official run ID/revision")
            check(re.fullmatch(r"[0-9]{2}-[0-9]{2}-[0-9]{2}/"+ident+"/"+ident+r"\.pgn\.gz",r["archive_path"]),
                  "invalid official archive path")
            for k in ("archive_sha256","metadata_sha256"):
                check(re.fullmatch("[0-9a-f]{64}",r[k]),"missing locked digest")
            check(out.setdefault(ident,r)==r,"conflicting official locks")
    return out


def source_tags(item,approved,meta_dir,meta,storm):
    src=item["source"]
    if storm:
        check(src=="storm_selfplay" and item.get("provenance") and item.get("engine_sha256"),
              "not a declared local Storm engine match")
        book=item["book_sha256"]
        check(re.fullmatch("[0-9a-f]{64}",book),"missing local book digest")
        if "generation_plan_sha256" in item:
            plan=item["generation_plan_sha256"]
            check(re.fullmatch("[0-9a-f]{64}",plan),"missing local plan digest")
            rank="storm-plan:"+plan
        else:
            check("metadata_sha256" in item and "result_log_sha256" in item,"unverified historical match")
            rank="storm-historical:"+item["metadata_sha256"]
        return (src,rank,"storm-book:"+book)
    ident=item["test_id"]
    check(src=="strong_engine" and ident in approved and meta_dir,"not an approved strong-engine source")
    lock=approved[ident]
    prefix="https://huggingface.co/datasets/official-stockfish/fishtest_pgns/resolve/"+lock["revision"]+"/"
    check(item["archive_sha256"]==lock["archive_sha256"] and item["metadata_sha256"]==lock["metadata_sha256"]
          and item["source_url"]==prefix+lock["archive_path"]
          and item["metadata_url"]==prefix+lock["archive_path"][:-7]+".json", "source does not match official lock")
    if ident not in meta:
        path=meta_dir/(ident+".json")
        check(sha(path)==lock["metadata_sha256"],"official metadata bytes do not match lock")
        obj=json.loads(path.read_text())
        check(obj["_id"]==ident and obj["args"].get("adjudication") is False, "wrong run or adjudicated metadata")
        meta[ident]=obj["args"]
    book=meta[ident]["book"]
    check(book==item["run_config"]["book"],"book does not match official run metadata")
    return src,ident,book


def local_registry(path):
    """Expand only the producer's checksum-pinned, completed local Storm shard records."""
    root=path.parent.resolve()
    spec=json.loads(path.read_text())
    check(spec.get("version")==1 and isinstance(spec.get("shards"),list),"invalid producer registry")
    manifests=[]
    for shard in spec["shards"]:
        m=(root/shard["manifest"]).resolve()
        pg=(root/shard["pgn"]).resolve()
        check(m.is_relative_to(root) and pg.is_relative_to(root) and sha(m)==shard["sha256"],
              "unexpected path or producer-manifest checksum mismatch")
        items=json.loads(m.read_text())["inputs"]
        check(len(items)==1,"expected a one-chunk producer manifest")
        item=items[0]
        check(item["source"]=="storm_selfplay" and (m.parent/item["path"]).resolve()==pg
              and item["sha256"]==shard["pgn_sha256"] and item["generation_plan_sha256"]==shard["plan_sha256"]
              and item["slot_range"]==shard["slot_range"] and item["verified_games"]==shard["verified_games"],
              "registered Storm shard metadata differs from its manifest")
        manifests.append(m)
    return manifests


def index(db, manifests, storm_manifests, approved, metadata_dir):
    meta={}; scanned=skipped=records=0
    for manifest,local in [(p,False) for p in manifests]+[(p,True) for p in storm_manifests]:
        for item in json.loads(manifest.read_text())["inputs"]:
            src,run,book=source_tags(item,approved,metadata_dir,meta,local)
            h=item["sha256"];check(re.fullmatch("[0-9a-f]{64}",h),"invalid PGN digest")
            cached=db.execute("SELECT src,run,book FROM chunks WHERE sha=?",(h,)).fetchone()
            if cached:
                check(cached==(src,run,book),"conflicting declarations for cached chunk")
                skipped+=1
                continue
            path=(manifest.parent/item["path"]).resolve()
            st=path.stat()
            check(sha(path)==h,"PGN chunk bytes do not match immutable manifest")
            with db, path.open(encoding="utf-8-sig") as f:
                db.execute("BEGIN IMMEDIATE")
                n=0
                while (gid:=chess.pgn.read_game(f,Visitor=GameID)) is not None:
                    db.execute("INSERT OR IGNORE INTO origin VALUES(?,?,?,?)",(gid,src,run,book));n+=1
                now=path.stat()
                check((st.st_size,st.st_ino,st.st_mtime_ns)==(now.st_size,now.st_ino,now.st_mtime_ns),
                      "PGN chunk changed during reading")
                if not local:
                    check(n==item["screen_pass_games"],"normalized PGN count differs from screened count")
                db.execute("INSERT INTO chunks VALUES(?,?,?,?,?)",(h,src,run,book,n))
            scanned+=1;records+=n
    return {"new_chunks":scanned,"cached_chunks":skipped,"new_raw_games":records}


def report(db,dataset,audit,require_storm=False,progress=0,strict_cross_source=False):
    audit_obj=json.loads(audit.read_text());check(audit_obj.get("accepted") is True,"unaccepted independent audit")
    # A target-met publication carries its own digest-bound summary. Protect the
    # final release even for previously launched clients without the new flag.
    summary=dataset.parent/"summary.json"
    if require_storm and summary.exists():
        meta=json.loads(summary.read_text())
        if meta.get("target_met") is True:
            check(meta["dataset_sha256"]==audit_obj["dataset_sha256"],"final summary/audit digest mismatch")
            strict_cross_source=True
    db.executescript("""DROP TABLE IF EXISTS temp.sample; DROP TABLE IF EXISTS temp.tagged; DROP TABLE IF EXISTS temp.mixed_src;
    CREATE TEMP TABLE sample(gid TEXT PRIMARY KEY,src TEXT,part TEXT,grp TEXT,y REAL,n INTEGER) WITHOUT ROWID;""")
    h=hashlib.sha256()
    with dataset.open("rb") as f:
        for i,line in enumerate(f,1):
            h.update(line);m=json.loads(line)
            cur=db.execute("""INSERT INTO sample VALUES(?,?,?,?,?,1) ON CONFLICT(gid) DO UPDATE SET n=n+1
             WHERE src=excluded.src AND part=excluded.part AND y=excluded.y AND grp=excluded.grp""",
             (m["game_id"],m["source"],m["split"],m["opening_group"],m["outcome"]))
            check(cur.rowcount==1,"audited data has inconsistent game metadata")
            if progress and i%progress==0:print(f"source coverage: {i:,} rows",file=sys.stderr,flush=True)
    check(audit_obj["dataset_sha256"]==h.hexdigest(),"audited dataset SHA256 mismatch")
    check(db.execute("SELECT count(*),sum(n) FROM sample").fetchone()==(audit_obj["games"],audit_obj["rows"]),
          "audited game or row count mismatch")
    # This index may include additional inputs unavailable when an older snapshot
    # was published. Preserve old row counts but do not credit ambiguous content
    # to one experiment. A canonical final corpus must quarantine both origins.
    db.execute("CREATE TEMP TABLE mixed_src(gid TEXT PRIMARY KEY) WITHOUT ROWID")
    db.execute("INSERT INTO mixed_src SELECT gid FROM origin GROUP BY gid HAVING min(src)<>max(src)")
    raw_mixed=db.execute("SELECT count(*) FROM mixed_src").fetchone()[0]
    mixed_games,mixed_rows=db.execute(
        "SELECT count(*),coalesce(sum(s.n),0) FROM sample s JOIN mixed_src m ON m.gid=s.gid").fetchone()
    if strict_cross_source:
        check(not mixed_games, f"quarantined cross-source content in published data: {mixed_games} games, {mixed_rows} rows")
    # Distinct total, even when the same game is in multiple chunks/runs.
    db.execute("""CREATE TEMP TABLE tagged AS
        SELECT s.*,CASE count(DISTINCT o.run) WHEN 0 THEN '(unmapped)' WHEN 1 THEN min(o.run)
          ELSE '(multiple runs)' END AS run, CASE count(DISTINCT o.book) WHEN 0 THEN '(unmapped)'
          WHEN 1 THEN min(o.book) ELSE '(multiple books)' END AS book
        FROM sample s LEFT JOIN origin o ON o.gid=s.gid AND o.src=s.src GROUP BY s.gid""")
    db.execute("UPDATE tagged SET run='(cross-source: ineligible)',book='(cross-source: ineligible)' WHERE gid IN (SELECT gid FROM mixed_src)")
    missing=dict(db.execute("SELECT src,count(*) FROM tagged WHERE run='(unmapped)' GROUP BY src"))
    check(not missing.get("strong_engine"),f"unmapped approved-source games: {missing}")
    if require_storm:check(not missing.get("storm_selfplay"),f"unmapped local Storm games: {missing}")
    result={}
    for dim in ("run","book"):
        groups={}
        for src,regime,part,n,rows in db.execute(f"SELECT src,{dim},part,count(*),sum(n) FROM tagged GROUP BY 1,2,3"):
            groups[src,regime,part]={"games":n,"rows":rows,"white_wdl_games":{},"white_wdl_rows":{}}
        for src,regime,part,y,n,r in db.execute(
            f"SELECT src,{dim},part,y,count(*),sum(n) FROM tagged GROUP BY 1,2,3,4"):
            key={1.:"white_win",.5:"draw",0.:"black_win"}[y];v=groups[src,regime,part]
            v["white_wdl_games"][key]=n;v["white_wdl_rows"][key]=r
        for src,regime,part,c,g,g2,r,r2,mx in db.execute(f"""SELECT src,reg,part,count(*),sum(g),sum(g*g),sum(n),sum(n*n),max(g)
            FROM (SELECT src,{dim} AS reg,part,grp,count(*) AS g,sum(n) AS n FROM tagged GROUP BY 1,2,3,4)
            GROUP BY 1,2,3"""):
            groups[src,regime,part].update(opening_groups=c,effective_groups_by_game_mass=g*g/g2,
                effective_groups_by_row_mass=r*r/r2,largest_group_game_share=mx/g)
        partitions={}
        for (s,r,p),v in sorted(groups.items()):partitions.setdefault(s,{}).setdefault(r,{})[p]=v
        result['by_'+dim]=partitions
    return dict(dataset_sha256=h.hexdigest(),rows=audit_obj["rows"],games=audit_obj["games"],
        unmapped_games=missing,cross_source_content=dict(raw_ids=raw_mixed,published_ids=mixed_games,
        published_rows=mixed_rows,strict_final_guard=strict_cross_source),**result, interpretation="Coverage only; no relabelling, predictions, selection, or "
        "split changes. Known FEN root groups need not identify independent opening families. Run/book holdouts must "
        "be declared before using them to fit, tune, or select. Storm historical book tags are exact input hashes.")


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db",type=Path,required=True)
    sub=p.add_subparsers(dest="action",required=True)
    i=sub.add_parser("index");i.add_argument("--manifest",type=Path,action="append",default=[])
    i.add_argument("--storm-manifest",type=Path,action="append",default=[])
    i.add_argument("--storm-registry",type=Path,help="verified local self-play producer registry (append-only shard manifests)")
    i.add_argument("--lock",type=Path,action="append",default=[]);i.add_argument("--metadata-dir",type=Path)
    r=sub.add_parser("report");r.add_argument("--dataset",type=Path,required=True);r.add_argument("--audit",type=Path,required=True)
    r.add_argument("--strict-cross-source",action="store_true",help="Final corpus: fail if any published game has both raw source identities. Historical reports instead mark it ineligible.")
    r.add_argument("--out",type=Path,required=True);r.add_argument("--require-storm",action="store_true")
    r.add_argument("--progress",type=int,default=0)
    a=p.parse_args()
    db=connect(a.db)
    try:
        if a.action=="index":
            local=a.storm_manifest+(local_registry(a.storm_registry) if a.storm_registry else [])
            out=index(db,a.manifest,local,locks(a.lock),a.metadata_dir)
        else:
            out=report(db,a.dataset,a.audit,a.require_storm,a.progress,a.strict_cross_source)
            with a.out.open('x') as f:json.dump(out,f,indent=2,sort_keys=True);f.write('\n')
            out={k:v for k,v in out.items() if k not in ('by_run','by_book')}
        print(json.dumps(out))
    except (KeyError,ValueError,OSError,sqlite3.Error) as ex:
        p.exit(1,f"source-coverage: {ex}\n")
    finally:db.close()


if __name__=="__main__":main()
