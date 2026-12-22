#!/usr/bin/env python3
"""Incremental disk-backed builder for outcome-labelled classical training data.

--manifest uses data.py's inputs (path, sha256, source, provenance, book_plies).
Supply immutable, uncompressed UTF-8 PGN chunks. Completed chunks are skipped;
byte/decoder offsets are checkpointed atomically with rows after each batch.
A growing DB has NO frozen split: publishing always recomputes global opening
components and duplicate ownership before writing an immutable snapshot. Only
use a published snapshot as a training input; exclude it before future blind
tests. Pass --exclude DIR for each earlier corpus (persistent, fail closed).
--out must be a new path or our publication symlink; old snapshots are retained.
SQLite/WAL holds all positions and cross-input intermediates. RAM holds one batch
of games plus distinct opening aliases (not sampled positions) at publication.
"""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from hashlib import sha256
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import uuid

import chess
import chess.pgn
import data

SOURCES = data.SOURCES
SPLITS = data.SPLITS
DDL = """
CREATE TABLE IF NOT EXISTS config(spec TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS manifests(sha TEXT PRIMARY KEY,name TEXT NOT NULL,complete INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS inputs(sha TEXT PRIMARY KEY, source TEXT, book INTEGER, info TEXT,
    offset TEXT NOT NULL DEFAULT '0', complete INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS counts(source TEXT, k TEXT, n INTEGER, PRIMARY KEY(source,k)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS games(id INTEGER PRIMARY KEY,gid TEXT NOT NULL UNIQUE,source TEXT NOT NULL,
    y REAL NOT NULL,book INTEGER NOT NULL,sample_choice TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS aliases(g INTEGER,k TEXT,PRIMARY KEY(g,k)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS paths(g INTEGER,k TEXT,PRIMARY KEY(g,k)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS setups(k TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS obs(pos TEXT,g INTEGER,fen TEXT NOT NULL,priority TEXT NOT NULL,
    PRIMARY KEY(pos,g)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS obs_game ON obs(g);
CREATE TABLE IF NOT EXISTS ambiguous_games(g INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS ambiguous_records(g INTEGER,source TEXT,y REAL,book INTEGER,choice TEXT,input_sha TEXT,PRIMARY KEY(g,source,y,book,choice,input_sha)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ambiguous_pos(k TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS prior(info TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS prior_match(info TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS excluded_pos(k TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS excluded_gid(k TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS excluded_open(k TEXT PRIMARY KEY) WITHOUT ROWID;
"""


def connect(path, seed, family_plies, per_game):
    if not 1 <= family_plies <= 512 or per_game < 1:
        raise ValueError("invalid extraction depth or per-game limit")
    db = sqlite3.connect(path, timeout=120)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA temp_store=FILE")
    db.execute("PRAGMA cache_size=-49152")
    db.executescript(DDL)
    cfg = json.dumps(dict(version=1, seed=seed, per_game=per_game, family_plies=family_plies,
                          chess_version=chess.__version__, extractor_sha256=data.file_sha(Path(data.__file__))),
                     sort_keys=True)
    with db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute("SELECT spec FROM config").fetchone()
        if existing and existing[0] != cfg:
            raise ValueError("DB extraction settings/version differ; use original options or a new DB")
        if not existing:
            db.execute("INSERT INTO config VALUES (?)", (cfg,))
    return db


def config(db):
    return json.loads(db.execute("SELECT spec FROM config").fetchone()[0])


def replay(game, options):
    src, book, family, seed, per = options
    try:
        r = data.extract(game, src, book, family, seed, per)
    except data.Rejected as err:
        return str(err)
    # Exact normalized EPD strings, not digests, define duplicate positions.
    samples = [(data.position_key(chess.Board(fen)), fen) for fen in r.samples]
    return (r.game_id, src, r.label, int(game.headers.get("BookPly", book)), r.keys, r.setup, r.book_path, samples)


def seek_replay(task):
    path, offset, options = task
    with open(path, encoding="utf-8-sig") as f:
        f.seek(offset)
        game = chess.pgn.read_game(f, Visitor=data.RecordBuilder)
        if game is None:
            raise ValueError("cannot replay indexed game")
        return replay(game, options)


def add_game(db, r, seed, counts, source, input_sha=""):
    counts["read"] += 1
    if isinstance(r, str):
        counts[r] += 1
        return
    gid, src, y, book, aliases, setup, path, samples = r
    if src != source:
        raise ValueError("wrong worker source")
    choice = data.digest(sorted(samples))
    old = db.execute("SELECT id,source,y,book,sample_choice FROM games WHERE gid=?", (gid,)).fetchone()
    if old:
        g, oldsrc, oldy, oldbook, oldchoice = old
        if y != oldy:
            raise ValueError(f"conflicting source or result for duplicate game {gid}")
        # Conservative duplicate record rule: larger supplied book cut first;
        # break ties independent of arrival or final label, never add extra rows.
        ambiguous = src != oldsrc or db.execute("SELECT 1 FROM ambiguous_games WHERE g=?", (g,)).fetchone()
        if ambiguous:
            # Identical start and legal trajectory, independently played in different
            # pools. Do not choose a label/source by import order or count it twice.
            db.execute("INSERT OR IGNORE INTO ambiguous_games VALUES (?)",(g,))
            db.execute("INSERT OR IGNORE INTO ambiguous_records VALUES (?,?,?,?,?,?)",(g,oldsrc,oldy,oldbook,oldchoice,""))
            db.execute("INSERT OR IGNORE INTO ambiguous_records VALUES (?,?,?,?,?,?)",(g,src,y,book,choice,input_sha))
            db.execute("INSERT OR IGNORE INTO ambiguous_pos SELECT pos FROM obs WHERE g=?",(g,))
            db.executemany("INSERT OR IGNORE INTO ambiguous_pos VALUES (?)", ((pos,) for pos,_ in samples))
            counts["ambiguous_source_record"] += 1
        replace = not ambiguous and (-book, choice) < (-oldbook, oldchoice)
        if replace:
            db.execute("DELETE FROM obs WHERE g=?", (g,))
            db.execute("UPDATE games SET book=?,sample_choice=? WHERE id=?", (book, choice, g))
        counts["duplicate_game"] += 1
    else:
        g = db.execute("INSERT INTO games(gid,source,y,book,sample_choice) VALUES (?,?,?,?,?)",
                       (gid, src, y, book, choice)).lastrowid
        counts["verified_games"] += 1
        replace = True
    db.executemany("INSERT OR IGNORE INTO aliases VALUES (?,?)", ((g,k) for k in aliases))
    db.executemany("INSERT OR IGNORE INTO paths VALUES (?,?)", ((g,k) for k in set(path)))
    if setup:
        db.execute("INSERT OR IGNORE INTO setups VALUES (?)", (setup,))
    if replace:
        smallest = {}
        for pos, fen in samples:
            smallest[pos] = min(fen, smallest.get(pos, fen))
        db.executemany("INSERT INTO obs VALUES (?,?,?,?)",
                       ((pos,g,fen,data.digest("dedup",seed,gid,pos)) for pos,fen in smallest.items()))


def import_manifest(db, manifest, batch_size=32, workers=1, report_every=1000):
    if not 1 <= workers <= 2 or not 1 <= batch_size <= 512:
        raise ValueError("workers must be 1–2; batch size must be 1–512")
    cfg = config(db)
    # Spawn, not fork: children must not inherit a live SQLite connection/locks.
    pool_ctx = (ProcessPoolExecutor(workers, mp_context=multiprocessing.get_context("spawn"))
                if workers > 1 else nullcontext(None))
    manifest_bytes = manifest.read_bytes()
    manifest_sha = sha256(manifest_bytes).hexdigest()
    inputs = json.loads(manifest_bytes)["inputs"]
    if not isinstance(inputs,list) or not inputs:
        raise ValueError("no PGN inputs in manifest")
    with db:
        db.execute("INSERT OR IGNORE INTO manifests(sha,name) VALUES (?,?)",(manifest_sha,manifest.name))
    with pool_ctx as pool:
        for item in inputs:
            source, sha = item["source"], item["sha256"]
            book = item.get("book_plies", 0)
            if source not in SOURCES or not item.get("provenance") or type(book) is not int or not 0 <= book <= 512:
                raise ValueError("invalid source, provenance, or book depth")
            path = (manifest.parent/item["path"]).resolve()
            initial = path.stat()
            if data.file_sha(path) != sha:
                raise ValueError(f"input digest mismatch: {path.name}")
            info = json.dumps({**item, "path": Path(item["path"]).name}, sort_keys=True)
            with db:
                db.execute("INSERT OR IGNORE INTO inputs(sha,source,book,info) VALUES (?,?,?,?)",
                           (sha,source,book,info))
            oldsrc, oldbook, offset, done = db.execute(
                "SELECT source,book,offset,complete FROM inputs WHERE sha=?", (sha,)).fetchone()
            if (oldsrc,oldbook) != (source,book):
                raise ValueError(f"same PGN bytes redeclared with a different source/book: {path.name}")
            if done:
                continue
            opts = (source, book, cfg["family_plies"], cfg["seed"], cfg["per_game"])
            seen = 0
            with path.open(encoding="utf-8-sig") as f:
                f.seek(int(offset))
                while True:
                    pending, finished = [], False
                    for _ in range(batch_size):
                        off = f.tell()
                        if pool:
                            if chess.pgn.read_headers(f) is None:
                                finished = True
                                break
                            pending.append((str(path),off,opts))
                        else:
                            game = chess.pgn.read_game(f, Visitor=data.RecordBuilder)
                            if game is None:
                                finished = True
                                break
                            pending.append(replay(game,opts))
                    records = list(pool.map(seek_replay,pending,chunksize=1)) if pool else pending
                    current = path.stat()
                    if (initial.st_ino,initial.st_size,initial.st_mtime_ns) != (current.st_ino,current.st_size,current.st_mtime_ns):
                        raise ValueError("PGN changed during import; immutable chunks required")
                    now = str(f.tell())
                    with db:
                        db.execute("BEGIN IMMEDIATE")
                        # Another writer cannot double count or advance an obsolete checkpoint.
                        if (str(offset),0) != db.execute("SELECT offset,complete FROM inputs WHERE sha=?",(sha,)).fetchone():
                            raise ValueError("concurrent import of the same chunk; retry after it finishes")
                        counts = Counter()
                        for r in records:
                            add_game(db,r,cfg["seed"],counts,source,sha)
                        db.executemany("INSERT INTO counts VALUES (?,?,?) ON CONFLICT(source,k) DO UPDATE SET n=n+excluded.n",
                                       ((source,k,v) for k,v in counts.items()))
                        db.execute("UPDATE inputs SET offset=?,complete=? WHERE sha=?",(now,int(finished),sha))
                    if report_every and (seen//report_every < (seen+len(records))//report_every or finished):
                        print(f"{source} {path.name}: processed_this_run={seen+len(records)} eof={finished}",file=sys.stderr,flush=True)
                    seen += len(records)
                    offset = now
                    if finished:
                        break
    with db:
        db.execute("UPDATE manifests SET complete=1 WHERE sha=?",(manifest_sha,))


def exclude(db, directory):
    directory = directory.resolve()
    summ = json.loads((directory/"summary.json").read_text())
    ds, keys = directory/"dataset.jsonl", directory/"opening-keys.json"
    sha = data.file_sha(ds)
    keys_sha = data.file_sha(keys)
    if summ.get("opening_keys_sha256", keys_sha) != keys_sha:
        raise ValueError("prior opening keys digest mismatch")
    if sha != summ["dataset_sha256"] or summ["family_plies"] != config(db)["family_plies"]:
        raise ValueError("prior corpus digest or opening family depth mismatch")
    info = json.dumps(dict(dataset_sha256=sha, opening_keys_sha256=keys_sha), sort_keys=True)
    if db.execute("SELECT 1 FROM prior WHERE info=?", (info,)).fetchone():
        return
    seen = 0
    with db:
        alias = json.loads(keys.read_text())
        if not isinstance(alias,list) or any(not isinstance(k,str) or not k for k in alias):
            raise ValueError("invalid prior opening-keys.json")
        db.executemany("INSERT OR IGNORE INTO excluded_open VALUES (?)", ((k,) for k in alias))
        db.executemany("INSERT OR IGNORE INTO excluded_pos VALUES (?)", ((k,) for k in alias))
        with ds.open() as f:
            for line in f:
                m = json.loads(line)
                db.execute("INSERT OR IGNORE INTO excluded_pos VALUES (?)", (data.position_key(chess.Board(m["fen"])),))
                db.execute("INSERT OR IGNORE INTO excluded_gid VALUES (?)", (m["game_id"],))
                seen += 1
        if seen != summ["unique_rows"]:
            raise ValueError("prior corpus count mismatch")
        db.execute("INSERT INTO prior VALUES (?)",(info,))


def exclude_match(db, plan):
    spec = json.loads(plan.read_text())
    family = config(db)["family_plies"]
    if spec.get("family_plies",4) != family or not spec.get("openings"):
        raise ValueError("match plan family depth mismatch or empty plan")
    keys = set()
    for opening in spec["openings"]:
        moves = opening["moves"]
        if not family <= len(moves) <= 512:
            raise ValueError("invalid match opening length")
        b = chess.Board()
        for i,m in enumerate(moves,1):
            if b.outcome() is not None or b.parse_uci(m) not in b.legal_moves:
                raise ValueError("illegal match opening")
            b.push_uci(m)
            if i == family:
                prefix = data.position_key(b)
        if opening["opening_group"] != prefix:
            raise ValueError("published match family disagrees with replay")
        keys.update((prefix,data.position_key(b)))
    info = json.dumps(dict(plan_sha256=data.file_sha(plan), unique_family_and_root_keys=len(keys)),sort_keys=True)
    with db:
        for table in ("excluded_open","excluded_pos"):
            db.executemany(f"INSERT OR IGNORE INTO {table} VALUES (?)", ((k,) for k in keys))
        db.execute("INSERT OR IGNORE INTO prior_match VALUES (?)",(info,))


def reconcile(db, seed):
    # Only explicit FEN starts join paths at intermediate plies; never connect
    # standard games just because they both started 1.e4.
    db.execute("CREATE TEMP TABLE active(g INTEGER,k TEXT,PRIMARY KEY(g,k)) WITHOUT ROWID")
    db.execute("INSERT INTO active SELECT * FROM aliases")
    db.execute("INSERT OR IGNORE INTO active SELECT p.g,p.k FROM paths p JOIN setups s ON p.k=s.k")
    parents = {}
    def root(k):
        parents.setdefault(k,k)
        while k != parents[k]:
            parents[k] = parents[parents[k]]
            k = parents[k]
        return k
    prev_g = first = None
    for g,k in db.execute("SELECT g,k FROM active ORDER BY g,k"):
        r = root(k)
        if g != prev_g:
            first, prev_g = r, g
        else:
            parents[r] = root(first)
    members = defaultdict(list)
    for k in parents:
        members[root(k)].append(k)
    db.execute("CREATE TEMP TABLE groups(k TEXT PRIMARY KEY,grp TEXT,split TEXT) WITHOUT ROWID")
    for keys in members.values():
        grp = data.digest(sorted(keys))
        u = int(data.digest("split",seed,grp)[:8],16)/2**32
        split = "train" if u < .7 else "validation" if u < .85 else "test"
        db.executemany("INSERT INTO groups VALUES (?,?,?)", ((k,grp,split) for k in keys))
    db.execute("CREATE TEMP TABLE plan(g INTEGER PRIMARY KEY,grp TEXT,split TEXT)")
    db.execute("INSERT INTO plan SELECT a.g,MIN(z.grp),MIN(z.split) FROM active a JOIN groups z USING(k) GROUP BY a.g")
    db.execute("CREATE TEMP TABLE blocked(grp TEXT PRIMARY KEY) WITHOUT ROWID")
    for q in ["SELECT z.grp FROM groups z JOIN excluded_open e USING(k)",
              "SELECT z.grp FROM groups z JOIN excluded_pos e USING(k)",
              "SELECT p.grp FROM plan p JOIN games g ON g.id=p.g JOIN excluded_gid e ON e.k=g.gid",
              "SELECT p.grp FROM plan p JOIN paths a ON a.g=p.g JOIN excluded_open e ON e.k=a.k"]:
        db.execute("INSERT OR IGNORE INTO blocked "+q)
    db.execute("CREATE TEMP TABLE winners(rank TEXT,fen TEXT,y REAL,gid TEXT,grp TEXT,split TEXT,source TEXT)")
    # obs's composite PK stores EPD text first, enabling a bounded scan. Stream
    # the minimum keyed game per position, never a list of all its occurrences.
    sql = """SELECT o.pos,o.fen,o.priority,g.gid,g.source,g.y,p.grp,p.split,b.grp
             FROM obs o CROSS JOIN games g ON g.id=o.g CROSS JOIN plan p ON p.g=o.g
             LEFT JOIN blocked b ON b.grp=p.grp
             WHERE NOT EXISTS (SELECT 1 FROM excluded_pos e WHERE e.k=o.pos)
             AND NOT EXISTS (SELECT 1 FROM ambiguous_games a WHERE a.g=o.g)
             AND NOT EXISTS (SELECT 1 FROM ambiguous_pos a WHERE a.k=o.pos)
             ORDER BY o.pos"""
    last, win, first_split, crossed, forbidden = None,None,None,False,False
    cross = contaminated = 0
    def flush():
        nonlocal cross, contaminated
        if forbidden:
            contaminated += 1
        elif crossed:
            cross += 1
        elif win:
            _,gid,fen,src,y,grp,split = win
            db.execute("INSERT INTO winners VALUES (?,?,?,?,?,?,?)",
                       (data.digest("cap",seed,last),fen,y,gid,grp,split,src))
    for pos,fen,priority,gid,src,y,grp,split,is_blocked in db.execute(sql):
        if pos != last:
            flush()
            last,win,first_split,crossed,forbidden = pos,None,split,False,False
        crossed |= split != first_split
        forbidden |= is_blocked is not None
        row = (priority,gid,fen,src,y,grp,split)
        if win is None or row < win:
            win = row
    flush()
    return cross, contaminated


def status(db):
    inputs = db.execute("SELECT count(*),COALESCE(sum(complete),0) FROM inputs").fetchone()
    return dict(input_files=inputs[0], completed_inputs=inputs[1],
                verified_distinct_games=dict(db.execute("SELECT source,count(*) FROM games WHERE id NOT IN (SELECT g FROM ambiguous_games) GROUP BY source")),
                quarantined_mixed_source_games=db.execute("SELECT count(*) FROM ambiguous_games").fetchone()[0],
                quarantined_position_keys=db.execute("SELECT count(*) FROM ambiguous_pos").fetchone()[0],
                normalized_game_position_observations=db.execute("SELECT count(*) FROM obs").fetchone()[0],
                note="Observation counts are not globally unique eligible positions; publish to reconcile.")


def write_json(path, obj):
    with path.open("w",encoding="utf-8") as f:
        json.dump(obj,f,indent=2,sort_keys=True)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(db, out, target=None, strong_share=None, no_prior=False):
    if target is not None and target <= 0:
        raise ValueError("target must be positive")
    if strong_share is not None and (not 0 < strong_share < 1 or target is None):
        raise ValueError("source budget needs --target and a share strictly between 0 and 1")
    out = out.parent.resolve()/out.name  # normalize ../ without resolving the publication symlink itself
    out.parent.mkdir(parents=True,exist_ok=True)
    home = out.parent/("."+out.name+".snapshots")
    if out.is_symlink():
        if out.resolve().parent != home.resolve():
            raise ValueError("--out refers to an unrelated symlink")
    elif out.exists():
        raise ValueError("--out must be a fresh path or this builder's snapshot symlink")
    home.mkdir(exist_ok=True)
    cfg = config(db)
    try:
        db.execute("BEGIN")  # consistent WAL read snapshot, independent of future imports
        state = status(db)
        if db.execute("SELECT 1 FROM manifests WHERE complete=0").fetchone():
            raise ValueError("cannot publish incomplete manifest; resume import")
        if state["input_files"] == 0 or state["input_files"] != state["completed_inputs"]:
            raise ValueError("cannot publish: no inputs or an incomplete input; resume imports")
        if not no_prior and not db.execute("SELECT 1 FROM prior").fetchone():
            raise ValueError("supply --exclude PREVIOUS_CORPUS_DIR or explicitly --no-prior-corpus")
        cross, contaminated = reconcile(db,cfg["seed"])
        eligible = dict(db.execute("SELECT source,count(*) FROM winners GROUP BY source"))
        if target is not None:
            db.execute("CREATE INDEX temp.by_rank ON winners(source,rank,fen)")
            if strong_share is None:
                db.execute("DELETE FROM winners WHERE rowid NOT IN (SELECT rowid FROM winners ORDER BY rank,fen LIMIT ?)",(target,))
            else:
                strong = int(target*strong_share+.5)
                for src, n in zip(SOURCES,(target-strong,strong)):
                    db.execute("""DELETE FROM winners WHERE source=? AND rowid NOT IN
                        (SELECT rowid FROM winners WHERE source=? ORDER BY rank,fen LIMIT ?)""",(src,src,n))
        stage = Path(tempfile.mkdtemp(prefix="snapshot-",dir=home))
        dataset = stage/"dataset.jsonl"
        with dataset.open("w",encoding="utf-8",newline="\n") as f:
            for fen,y,gid,grp,split,src in db.execute(
                    "SELECT fen,y,gid,grp,split,source FROM winners ORDER BY split,grp,gid,fen"):
                m = dict(fen=fen,outcome=y,game_id=gid,opening_group=grp,split=split,source=src)
                f.write(json.dumps(m,sort_keys=True,separators=(",",":"))+"\n")
            f.flush(); os.fsync(f.fileno())
        # Group keys (including those without published samples) are the reserve
        # boundary. A later run can exclude every represented opening family.
        with (stage/"opening-keys.json").open("w") as f:
            f.write("[")
            for i,(key,) in enumerate(db.execute("""SELECT k FROM groups z WHERE NOT EXISTS
                    (SELECT 1 FROM blocked b WHERE b.grp=z.grp) ORDER BY k""")):
                f.write((",\n" if i else "\n")+json.dumps(key))
            f.write("\n]\n"); f.flush(); os.fsync(f.fileno())
        stats = {s:{split:dict(rows=0,games=0,groups=0,white_result_counts={})
                    for split in SPLITS} for s in SOURCES}
        for s,split,n,games,groups in db.execute("""SELECT source,split,count(*),count(DISTINCT gid),
                count(DISTINCT grp) FROM winners GROUP BY source,split"""):
            stats[s][split].update(rows=n,games=games,groups=groups)
        for s,split,y,n in db.execute("SELECT source,split,y,count(*) FROM winners GROUP BY source,split,y"):
            stats[s][split]["white_result_counts"][str(y)] = n
        counts = {s:{} for s in SOURCES}
        for s,k,n in db.execute("SELECT source,k,n FROM counts ORDER BY source,k"):
            counts[s][k] = n
        n = sum(v["rows"] for src in stats.values() for v in src.values())
        mixed = all(sum(v["rows"] for v in stats[s].values()) for s in SOURCES)
        both_in_all = all(v["rows"] for src in stats.values() for v in src.values())
        prior = [json.loads(x) for x, in db.execute("SELECT info FROM prior ORDER BY info")]
        excluded_overlap = db.execute("""SELECT count(*) FROM excluded_pos e WHERE EXISTS
                                         (SELECT 1 FROM obs o WHERE o.pos=e.k)""").fetchone()[0]
        meta = dict(schema=1, builder="sqlite-corpus-v1", **{k:cfg[k] for k in
                    ("seed","per_game","family_plies","chess_version","extractor_sha256")},
                    dataset_sha256=data.file_sha(dataset), opening_keys_sha256=data.file_sha(stage/"opening-keys.json"),
                    manifests=[dict(sha256=sha,name=name) for sha,name in db.execute("SELECT sha,name FROM manifests ORDER BY sha")],
                    inputs=[json.loads(info) for info, in db.execute("SELECT info FROM inputs ORDER BY sha")],
                    rejections_and_counts=counts, unique_eligible_before_cap=sum(eligible.values()),
                    eligible_by_source=eligible, unique_rows=n, stats=stats,
                    target=target, strong_share_budget=strong_share, target_met=(n>=target if target else None),
                    both_sources_present=bool(mixed), both_sources_in_every_split=bool(both_in_all),
                    prior_corpora=prior, prior_match_plans=[json.loads(i) for i, in db.execute("SELECT info FROM prior_match ORDER BY info")],
                    exact_prior_position_overlaps_removed=excluded_overlap,
                    excluded_opening_groups=db.execute("SELECT count(*) FROM blocked").fetchone()[0],
                    excluded_family_position_keys_removed=contaminated, cross_split_fens_removed=cross,
                    normalized_game_position_observations=state["normalized_game_position_observations"])
        write_json(stage/"summary.json",meta)
        sync_dir(stage); sync_dir(home)
        link = out.parent/("."+out.name+"."+uuid.uuid4().hex)
        try:
            link.symlink_to(stage.relative_to(out.parent),target_is_directory=True)
            os.replace(link,out)
            sync_dir(out.parent)
        finally:
            if link.is_symlink():
                link.unlink()
        return meta
    finally:
        db.rollback()  # discard only temp reconciliation tables, leaving ingestion durable


def main():
    p = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db",required=True,type=Path,help="persistent local SQLite database")
    p.add_argument("--manifest",action="append",type=Path,default=[],help="one or more v1 source manifests")
    p.add_argument("--out",type=Path,help="new publication symlink path (or existing builder-created symlink)")
    p.add_argument("--exclude",type=Path,action="append",default=[],help="reserve previous corpus directory, permanently in this DB")
    p.add_argument("--exclude-match",type=Path,action="append",default=[],help="reserve checked family/root aliases and positions from a prior paired_match.py plan")
    p.add_argument("--no-prior-corpus",action="store_true",help="explicitly permit publishing without any prior reserve")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--ingest-only",action="store_true",help="checkpoint chunks; do not publish")
    modes.add_argument("--publish-only",action="store_true",help="reconcile imported chunks; no new PGN")
    modes.add_argument("--status",action="store_true",help="print committed progress; no replay or publication")
    p.add_argument("--seed",type=int,default=1)
    p.add_argument("--family-plies",type=int,default=4)
    p.add_argument("--per-game",type=int,default=12)
    p.add_argument("--batch-size",type=int,default=32)
    p.add_argument("--workers",type=int,choices=(1,2),default=1,help="independent PGN replay processes (default 1)")
    p.add_argument("--target",type=int,help="cap unique rows via seeded, outcome-blind priority; report any shortage")
    p.add_argument("--strong-share",type=float,help="optional strict strong source fraction of target; never silently backfill")
    args = p.parse_args()
    if args.status and (args.manifest or args.exclude or args.exclude_match) or args.publish_only and args.manifest:
        p.error("invalid combination with status/publish-only")
    if not args.status and not args.publish_only and not args.manifest:
        p.error("missing --manifest")
    if not args.status and not args.ingest_only and args.out is None:
        p.error("missing --out")
    db = None
    try:
        if args.status:
            db = sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True)
            print(json.dumps(status(db),sort_keys=True),flush=True)
            return
        db = connect(args.db,args.seed,args.family_plies,args.per_game)
        for previous in args.exclude:
            exclude(db,previous)
        for plan in args.exclude_match:
            exclude_match(db,plan)
        for manifest in args.manifest:
            import_manifest(db,manifest,args.batch_size,args.workers)
        if args.status or args.ingest_only:
            print(json.dumps(status(db),sort_keys=True),flush=True)
        else:
            result = publish(db,args.out,args.target,args.strong_share,args.no_prior_corpus)
            print(json.dumps({k:result[k] for k in ("unique_eligible_before_cap","unique_rows","target","target_met",
                                                   "both_sources_in_every_split","dataset_sha256")},sort_keys=True),flush=True)
    except (ValueError,KeyError,OSError,sqlite3.Error) as err:
        p.exit(2,f"large_corpus: {err}\n")
    finally:
        if db is not None:
            db.close()


if __name__ == "__main__":
    main()
