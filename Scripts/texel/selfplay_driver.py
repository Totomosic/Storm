#!/usr/bin/env python3
"""Cloud-only bounded sequential self-play driver. Input: pinned local driver configuration."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from selfplay import atomic, file_sha, check_hash


def manager_active(out):
    with (out/"run.lock").open("a") as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: return True
        return False


def read_audit(path, cfg):
    d=json.loads(path.read_bytes())
    if not (d.get("accepted") is True and d.get("published_aliases_checked") and
            cfg["pilot_sha"] in {s["sha256"] for s in d.get("prior_corpora",[])} and
            cfg["match_sha"] in {s["sha256"] for s in d.get("reserved_match_plans",[])}):
        return None
    n=sum(d["by_split"][s]["storm_selfplay"]["rows"] for s in ["train","validation","test"])
    if type(n) is not int or not 0 <= n <= d["rows"]:
        raise ValueError("invalid source counts in audit")
    return n


def audited(root,cfg):
    candidates=set(root.glob("*-audit.json"))
    pointer=root/"storm-audit-pointer.json"
    if pointer.exists():
        ref=json.loads(pointer.read_bytes())
        p=(root/ref["path"]).resolve()
        if root not in p.parents: raise ValueError("external audit pointer")
        check_hash(p,ref["sha256"]); candidates.add(p)
    actual=[]
    for p in candidates:
        try: n=read_audit(p,cfg)
        except json.JSONDecodeError:
            # Never continue against an unreadable/in-flight count.
            raise RuntimeError(f"incomplete audit report: {p}; rerun after publication") from None
        if n is not None: actual.append((n,str(p.relative_to(root)),file_sha(p)))
    return max(actual,default=(0,None,None))


def register(registry,root,manifest,plan_hash,expected):
    entry=json.loads(manifest.read_bytes())["inputs"]
    if len(entry)!=1:raise ValueError("expected one immutable PGN per shard")
    item=entry[0]; pgn=(manifest.parent/item["path"]).resolve()
    if root not in pgn.parents:raise ValueError("PGN outside corpus directory")
    digits=list(expected)
    if (item["source"]!="storm_selfplay" or item["generation_plan_sha256"]!=plan_hash or
            item["partial"] or item["slot_range"]!=digits or item["attempted"]!=digits[1]-digits[0]):
        raise ValueError("incomplete or conflicting shard range")
    check_hash(pgn,item["sha256"])
    row=dict(manifest=manifest.relative_to(root).as_posix(),sha256=file_sha(manifest),
             pgn=pgn.relative_to(root).as_posix(),pgn_sha256=item["sha256"],slot_range=digits,
             plan_sha256=plan_hash,verified_games=item["verified_games"])
    state=json.loads(registry.read_bytes()) if registry.exists() else dict(version=1,shards=[])
    for old in state["shards"]:
        if old==row:return
        if old["manifest"]==row["manifest"] or old["pgn"]==row["pgn"]:
            raise ValueError("immutable registry entry changed")
        if old["plan_sha256"]==plan_hash and max(old["slot_range"][0],digits[0])<min(old["slot_range"][1],digits[1]):
            raise ValueError("overlapping registry allocation")
    state["shards"].append(row);atomic(registry,state)


def run(config):
    root=config.resolve().parent; cfg=json.loads(config.read_bytes())
    initial=root/cfg["initial"]; ext=root/cfg["extended"]; exe=(root/cfg["engine"]).resolve()
    script=Path(__file__).with_name("selfplay.py").resolve();registry=root/"storm-registry.json"
    for p,h in [(initial/"plan.json",cfg["initial_sha"]),(ext/"plan.json",cfg["extended_sha"]),
                (exe,cfg["engine_sha"]),(script,cfg["selfplay_sha"])]:
        check_hash(p,h)
    cfgsha=file_sha(config)
    total=2*len(json.loads((ext/"plan.json").read_bytes())["roots"])
    total_initial=2*len(json.loads((initial/"plan.json").read_bytes())["roots"])
    if not(0<cfg["chunk_games"]<=2000 and 0<total<=cfg["extended_max_games"]
           and cfg["min_free_gib"]>=3 and cfg["max_spool_gib"]>0 and cfg["storm_goal"]>0):
        raise ValueError("unsafe/missing batch or resource limits")
    cpus=cfg["cpus"]
    if not (len(cpus)==len(set(cpus)) and 1<=len(cpus)<=3):raise ValueError("invalid worker budget")
    with (root/"storm-driver.lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        deadline=time.monotonic()+cfg["max_invocation_hours"]*3600
        state=root/"storm-driver-state.json"
        def emit(status,**more):
            atomic(state,dict(status=status,pid=os.getpid(),updated_unix=int(time.time()),config_sha256=cfgsha,
                              cpus=cpus,**more))
            print(json.dumps(json.loads(state.read_bytes())),flush=True)
        def charge():
            size=0
            for top in (initial,ext,root/"storm-shards"):
                for p in top.rglob("*"):
                    if p.is_file(): size+=p.stat().st_size
            return size
        def stop():
            n,path,sha=audited(root,cfg)
            free=shutil.disk_usage(root).free
            used=charge()
            reason=(next((f for f in ("STOP_STORM","STOP_ALL") if (root/f).exists()),None)
                    or ("goal_reached" if n>=cfg["storm_goal"] else None)
                    or ("disk_headroom" if free < cfg["min_free_gib"]*2**30 else None)
                    or ("spool_budget" if used >= cfg["max_spool_gib"]*2**30 else None)
                    or ("invocation_deadline" if time.monotonic()>=deadline else None))
            if reason:emit("stopped",reason=reason,audited_storm_rows=n,audit=path,audit_sha=sha,
                           free_bytes=free,spool_bytes=used)
            return reason
        def call(*args):
            subprocess.run([sys.executable,"-B",str(script),*map(str,args)],check=True)
        def generate(folder,count):
            call("run","--out",folder,"--engine",exe,"--workers",len(cpus),"--cpus",*cpus,"--max-games",count)
        def publish(folder,ph,name,lo,hi):
            top=root/"storm-shards";top.mkdir(exist_ok=True)
            final=top/f"{name}-{lo:05d}-{hi-1:05d}"
            if not final.exists():
                with tempfile.TemporaryDirectory(prefix=".stage-",dir=top) as stage:
                    target=Path(stage)/"shard";target.mkdir()
                    call("export","--out",folder,"--start-slot",lo,"--stop-slot",hi,
                         "--pgn",target/"games.pgn","--manifest",target/"sources.json")
                    os.rename(target,final)
            register(registry,root,final/"sources.json",ph,(lo,hi))
        def wait_idle(folder):
            last=0
            while manager_active(folder):
                if time.monotonic()-last>60:
                    if stop():return False
                    emit("waiting_for_existing_manager",folder=folder.name)
                    last=time.monotonic()
                time.sleep(5)
            return True
        try:
            first=root/cfg["first_manifest"];check_hash(first,cfg["first_manifest_sha"])
            register(registry,root,first,cfg["initial_sha"],(0,cfg["first_stop"]))
            # Revalidate old hashes once on restart; no re-export of the first 256.
            for row in json.loads(registry.read_bytes())["shards"]:
                check_hash(root/row["manifest"],row["sha256"]);check_hash(root/row["pgn"],row["pgn_sha256"])
            if not wait_idle(initial) or stop():return
            init_count=len(list((initial/"games").glob("*.json")))
            if init_count<total_initial:
                emit("resuming_initial",remaining=total_initial-init_count)
                generate(initial,total_initial-init_count)
            publish(initial,cfg["initial_sha"],"initial",cfg["first_stop"],total_initial)
            # Monotone finite ranges. Interrupted ranges resume only their unfinished slots.
            for lo in range(0,total,cfg["chunk_games"]):
                hi=min(total,lo+cfg["chunk_games"])
                registered=json.loads(registry.read_bytes())["shards"]
                if any(row["plan_sha256"]==cfg["extended_sha"] and row["slot_range"]==[lo,hi] for row in registered):
                    continue
                if not wait_idle(ext) or stop():return
                n,path,sha=audited(root,cfg)
                count=sum((ext/"games"/f"{i:07}.json").exists() for i in range(lo,hi))
                emit("generating_extended",slot_range=[lo,hi],remaining_slots=hi-lo-count,
                     audited_storm_rows=n,audit=path,audit_sha=sha)
                if count<hi-lo:generate(ext,hi-lo-count)
                publish(ext,cfg["extended_sha"],"extended",lo,hi)
            emit("exhausted_frozen_plan",extended_slots=total)
        except Exception as e:
            emit("error",error=f"{type(e).__name__}: {e}")
            raise


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);p.add_argument("--config",type=Path,required=True)
    run(p.parse_args().config)
