"""Fetch hash-locked, non-adjudicated official Fishtest LTC runs in bounded shards.

This is a source adapter, NOT a result validator: the normal corpus importer
must still replay every admitted mainline and verify the final board/claim.
"""
import argparse
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess
import urllib.request
import time

REPO = "https://huggingface.co/datasets/official-stockfish/fishtest_pgns"
REASONS = {"White mates":"1-0", "Black mates":"0-1", "Draw by 3-fold repetition":"1/2-1/2",
           "Draw by insufficient mating material":"1/2-1/2", "Draw by fifty moves rule":"1/2-1/2",
           "Draw by stalemate":"1/2-1/2"}
LAST = re.compile(r'\{([^{}]*)\}\s*(1/2-1/2|1-0|0-1|\*)\s*\Z')
TAG = re.compile(r'^\[([A-Za-z0-9_]+) "([^"\n]*)"\]\s*$', re.M)


def file_hash(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def json_out(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, sort_keys=True, indent=2)+"\n")
    tmp.replace(path)


def urls(r):
    ident, rev, rel = r["id"], r["revision"], r["archive_path"]
    if (not re.fullmatch(r"[0-9a-f]{40}", rev) or not re.fullmatch(r"[0-9a-f]{24}", ident)
            or not re.fullmatch(r"[0-9]{2}-[0-9]{2}-[0-9]{2}/"+ident+"/"+ident+r"\.pgn\.gz", rel)):
        raise ValueError("not a pinned official Fishtest archive path")
    for field in ("archive_sha256","metadata_sha256"):
        if not re.fullmatch(r"[a-f0-9]{64}",r[field]):
            raise ValueError("missing SHA-256")
    root = f"{REPO}/resolve/{rev}/"
    url, meta = root+rel, root+rel[:-7]+".json"
    if r.get("archive_url",url) != url or r.get("metadata_url",meta) != meta:
        raise ValueError("explicit URLs must agree with pinned official paths")
    return url, meta


def fetch(url, path, expected, limit, exact=None):
    if path.exists():
        if path.stat().st_size <= limit and file_hash(path) == expected:
            return
        raise ValueError(f"Existing file failed verification: {path.name}")
    part = path.with_suffix(path.suffix+".part")
    for attempt in range(3):
        offset = part.stat().st_size if part.exists() else 0
        if exact and offset == exact and file_hash(part) == expected:
            part.replace(path)
            return
        if offset >= limit:
            raise ValueError(f"Bad partial file {part.name}")
        headers = {"Range":f"bytes={offset}-"} if offset else {}
        try:
            with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=90) as response:
                append = bool(offset and response.status == 206)
                if response.status == 206 and not re.fullmatch(
                        rf"bytes {offset}-\d+/(?:\d+|\*)", response.headers.get("Content-Range","")):
                    raise ValueError("invalid partial response")
                total = offset if append else 0
                with part.open("ab" if append else "wb") as out:
                    while block := response.read(1 << 18):
                        total += len(block)
                        if total > limit:
                            raise ValueError("download exceeds configured cap")
                        out.write(block)
            if (exact and total != exact) or file_hash(part) != expected:
                raise ValueError("download size/digest mismatch")
            part.replace(path)
            return
        except (OSError, TimeoutError):
            if attempt == 2:
                raise
            time.sleep(attempt+1)


def immutable_json(path, obj):
    """Never expose a partial or changed manifest to an active ingestion run."""
    content = json.dumps(obj, sort_keys=True, indent=2)+"\n"
    if path.exists():
        if path.read_text() != content:
            raise ValueError(f"already published different manifest at {path.name}")
        return
    tmp = path.with_suffix(".tmp")
    tmp.write_text(content)
    tmp.replace(path)


def raw_records(stream, max_game=1<<20):
    lines, size = [], 0
    for line in stream:
        if line.startswith("[Event "):
            if lines:
                yield "".join(lines)
            lines, size = [], 0
        elif not lines and not line.strip():
            continue
        elif not lines:
            raise ValueError("not an Event-delimited official PGN")
        size += len(line)
        if size > max_game:
            raise ValueError("one PGN exceeds cap")
        lines.append(line)
    if lines:
        yield "".join(lines)


def inspect(raw):
    head, sep, body = raw.partition("\n\n")
    h = dict(TAG.findall(head))
    if not sep or h.get("Termination","").strip().lower() not in ("", "normal"):
        return None,"explicit_non_normal_termination",None
    m = LAST.search(body)
    if not m:
        return None,"missing_final_announcement",None
    reason = m[1].rsplit(",",1)[-1].strip()
    if reason not in REASONS or REASONS[reason] != h.get("Result") or m[2] != h.get("Result"):
        return None,"nonlegal_announcement_or_result_mismatch",None
    # These normalized PGNs retain all original headers including setup, both
    # result markers, all SAN moves, and the final announcement. Only comments
    # carrying engine search data are omitted; original annotated gzip retained.
    # In orthodox PGNs fastchess retains every initial move from the opening
    # book and annotates each with {book}. Do not discard the training boundary.
    if "{book}" in body:
        marks = iter(re.finditer(r'\{([^{}]*)\}', body))
        prefix = 0
        for mark in marks:
            if mark[1] != "book":
                break
            prefix += 1
        if prefix != body.count("{book}") or "BookPly" in h or prefix > 512:
            return None, "ambiguous_book_boundary", None
        head += f'\n[BookPly "{prefix}"]'
    body = re.sub(r'\{[^{}]*\}', '', body[:m.start()])
    body = " ".join(body.split())+" {"+reason+"} "+m[2]
    return head+"\n\n"+body+"\n\n",reason,h.get("TimeControl","?")


def process(r, cache, out, chunk, max_games, max_inflate):
    url, meta_url = urls(r)
    if r["archive_bytes"] <= 0:
        raise ValueError("nonpositive archive size")
    raw, meta = cache/(r["id"]+".pgn.gz"), cache/(r["id"]+".json")
    fetch(meta_url,meta,r["metadata_sha256"],2<<20)
    fetch(url,raw,r["archive_sha256"],r["archive_bytes"],r["archive_bytes"])
    m = json.loads(meta.read_text()); args = m["args"]
    if (m["_id"] != r["id"] or args.get("adjudication") is not False
            or not m.get("finished") or not m.get("approved") or m.get("failed") or m.get("deleted")
            or float(str(args["tc"]).split("+")[0]) < 40
            or float(str(args["new_tc"]).split("+")[0]) < 40):
        raise ValueError(f"unapproved, failed, adjudicated or non-LTC run: {r['id']}")
    folder = out/r["id"]
    folder.mkdir(parents=True,exist_ok=True)
    records, stats, times, endings = [], Counter(), Counter(), Counter()
    buf, start, total_chars = [], 1, 0
    selected_meta = {k:args.get(k) for k in ("tc","new_tc","threads","book","book_depth","resolved_base","resolved_new","base_tag","new_tag","adjudication","base_options","new_options")}
    def flush(end):
        nonlocal buf,start
        if buf:
            path = folder/f"games-{start:07}-{end:07}.pgn"
            blob = "".join(buf).encode()
            if path.exists() and file_hash(path) != hashlib.sha256(blob).hexdigest():
                raise ValueError("existing chunk differs")
            if not path.exists():
                tmp=path.with_suffix(".tmp")
                tmp.write_bytes(blob)
                tmp.replace(path)
            records.append(dict(path=str(path.relative_to(out)),source="strong_engine",
                sha256=file_hash(path),book_plies=0,provenance="Official Fishtest Stockfish LTC self-play; "+r["id"]+
                "; adjudication disabled; see source archive and metadata; native search annotations never labels.",
                test_id=r['id'],source_url=url,metadata_url=meta_url,archive_sha256=r["archive_sha256"],
                metadata_sha256=r["metadata_sha256"],run_config=selected_meta,
                source_record_range=[start,end],screen_pass_games=len(buf)))
        buf,start=[],end+1
    with gzip.open(raw, "rt", encoding="utf-8-sig") as f:
        for n,pg in enumerate(raw_records(f),1):
            if max_games and n > max_games: break
            total_chars += len(pg)
            if total_chars > max_inflate:
                raise ValueError("uncompressed source exceeds cap")
            stats["examined"] += 1
            normalized,reason,tc = inspect(pg)
            if normalized:
                if (str(args["book"]).lower().endswith(".pgn") and '[FEN "' not in pg.partition("\n\n")[0]
                        and "{book}" not in pg):
                    raise ValueError("orthodox PGN with unmarked opening boundary")
                buf.append(normalized);endings[reason]+=1;times[tc]+=1
            else: stats[reason] += 1
            if len(buf) >= chunk:
                flush(n)
        flush(stats["examined"])
    if not records:
        raise ValueError("no legal-ending candidates")
    item = dict(test_id=r["id"],license="lgpl-3.0 (official repository card)",
                dataset_card=REPO+"/blob/"+r["revision"]+"/README.md",source_archive=url,
                metadata_url=meta_url, test_url="https://tests.stockfishchess.org/tests/view/"+r["id"],
                config=selected_meta,original_pgn_sha256=r["archive_sha256"],metadata_sha256=r["metadata_sha256"],
                original_pgn_scaled_time_controls=dict(times),announced_ending_candidates=dict(endings), screening_counts=dict(stats),
                note="Screening is not game acceptance; run the standard legal-replay importer. Shard source ordinals are inclusive.")
    json_out(folder/"source-audit.json",item)
    immutable_json(folder/"inputs.json", {"inputs":[{**r,"path":Path(r["path"]).name} for r in records]})
    return records


def rebuild_lock(selection, repository):
    """Use only run IDs/order, stage names & commit from the published cohort.
    Independently derive paths/sizes and digests from Git objects/LFS pointers;
    do not hydrate the game archive or trust hashes copied from the seed file.
    """
    rev = selection["revision"]
    if not re.fullmatch(r"[a-f0-9]{40}",rev):
        raise ValueError("exact metadata commit required")
    def git(*args):
        return subprocess.check_output(["git","-C",str(repository),*args])
    if git("rev-parse","--verify",rev+"^{commit}").decode().strip() != rev:
        raise ValueError("metadata commit unavailable")
    paths = git("ls-tree","-r","--name-only",rev).decode().splitlines()
    card = git("show",rev+":README.md").decode()
    license_name = re.search(r"^license: ([a-z0-9.-]+)$",card,re.M).group(1)
    records = []
    for wanted in selection["runs"]:
        ident = wanted["id"]
        if not re.fullmatch(r"[a-f0-9]{24}",ident):
            raise ValueError("invalid Fishtest ID")
        matches = [x for x in paths if x.endswith("/"+ident+"/"+ident+".pgn.gz")]
        if len(matches) != 1:
            raise ValueError("missing or ambiguous run path")
        rel = matches[0]; meta_path = rel[:-7]+".json"
        pointer = git("show",rev+":"+rel).decode()
        oid = re.search(r"^oid sha256:([a-f0-9]{64})$",pointer,re.M).group(1)
        size = int(re.search(r"^size ([0-9]+)$",pointer,re.M).group(1))
        meta = git("show",rev+":"+meta_path)
        if json.loads(meta)["_id"]!=ident:
            raise ValueError("metadata run identity mismatch")
        record = dict(id=ident,revision=rev,archive_path=rel,archive_sha256=oid,archive_bytes=size,
                      metadata_sha256=hashlib.sha256(meta).hexdigest(),stage=wanted["stage"])
        record["archive_url"],record["metadata_url"] = urls(record)
        records.append(record)
    return dict(version=1,repository=REPO,revision=rev,license_from_dataset_card=license_name,
                license_source_url=f"{REPO}/blob/{rev}/README.md",
                stage_chunk_games=selection["stage_chunk_games"],runs=records)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--lock",type=Path,required=True);p.add_argument("--cache",type=Path)
    p.add_argument("--out",type=Path);p.add_argument("--chunk-games",type=int,default=1000)
    p.add_argument("--max-run-bytes",type=int,default=80<<20);p.add_argument("--max-total-bytes",type=int,default=256<<20)
    p.add_argument("--max-inflate-bytes",type=int,default=900<<20)
    p.add_argument("--max-games-per-run",type=int,default=0,help="0 = all; otherwise bounded input prefix, independent of results")
    p.add_argument("--stage",help="select a named batch from a frozen public source lock")
    p.add_argument("--git-metadata",type=Path,help="no-checkout clone containing the pinned upstream Git commit")
    p.add_argument("--rebuild-lock",type=Path,help="write independently reconstructed provenance lock and stop")
    a=p.parse_args();selected=json.loads(a.lock.read_text())
    if a.git_metadata or a.rebuild_lock:
        if not (a.git_metadata and a.rebuild_lock):
            p.error("provide both --git-metadata and --rebuild-lock")
        immutable_json(a.rebuild_lock,rebuild_lock(selected,a.git_metadata))
        print("Rebuilt lock SHA-256:",file_hash(a.rebuild_lock))
        return
    if not (a.cache and a.out):
        p.error("--cache and --out required to fetch the source")
    runs=selected["runs"]
    if a.stage:
        runs=[r for r in runs if r.get("stage")==a.stage]
    if (not runs or min(a.chunk_games,a.max_run_bytes,a.max_total_bytes,a.max_inflate_bytes)<1
            or a.max_games_per_run<0 or any(not 0<r["archive_bytes"]<=a.max_run_bytes for r in runs)
            or sum(r["archive_bytes"] for r in runs)>a.max_total_bytes or len(runs)!=len({r['id'] for r in runs})):
        p.error("invalid run list/bounds")
    a.cache.mkdir(parents=True,exist_ok=True);a.out.mkdir(parents=True,exist_ok=True)
    records=[]
    for r in runs:
        records.extend(process(r,a.cache,a.out,a.chunk_games,a.max_games_per_run,a.max_inflate_bytes))
        print(r["id"],"ready:",len(records),"chunks ready",flush=True)
    immutable_json(a.out/"inputs.json",dict(inputs=records))

if __name__=="__main__":
    main()
