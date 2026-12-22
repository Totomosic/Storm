#!/usr/bin/env python3
"""Benchmark UCI engines on the *same* roots in a frozen paired_match plan (Linux)."""
import argparse
import asyncio
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import random
import re
import statistics
import time


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def search(exe, moves, nodes, hash_mb, cpu):
    cmd = [str(exe.resolve())]
    if cpu is not None:
        cmd = ["taskset", "-c", str(cpu), *cmd]
    proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.PIPE,
                                                stdout=asyncio.subprocess.PIPE)
    async def send(s):
        proc.stdin.write((s + "\n").encode())
        await proc.stdin.drain()

    async def line():
        value = await proc.stdout.readline()
        if not value:
            raise ValueError("engine quit before completing command")
        return value.decode().strip()

    async def through(tok):
        while await line() != tok:
            pass

    try:
        await send("uci")
        await through("uciok")
        await send(f"setoption name Threads value 1\nsetoption name Hash value {hash_mb}\nucinewgame")
        await send("position startpos moves " + " ".join(moves))
        await send("isready")
        await through("readyok")
        start = time.monotonic_ns()
        await send(f"go nodes {nodes}")
        final_nodes = 0
        iterations = []
        while True:
            output = await line()
            if output.startswith("bestmove "):
                elapsed = time.monotonic_ns() - start
                best = output.split()[1]
                if not re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", best) or final_nodes != nodes:
                    raise ValueError(f"fixed-node benchmark aborted: {final_nodes} vs {nodes} requested, {output}")
                break
            m = re.fullmatch(r"info nodes (\d+)", output)
            if m:
                final_nodes = int(m.group(1))
            # Only timing-independent parts of the engine's completed-depth outputs.
            if output.startswith("info depth ") and " pv " in output:
                tokens = output.split()
                iterations.append([int(tokens[2]), int(tokens[tokens.index("nodes")+1]),
                                   *tokens[tokens.index("score")+1:tokens.index("score")+3],
                                   " ".join(tokens[tokens.index("pv")+1:])])
        if not iterations:
            raise ValueError("no completed-depth results")
        await send("quit")
        if await proc.wait() != 0:
            raise ValueError("engine quit with error")
        return dict(nodes=final_nodes, wall_ns=elapsed, bestmove=best,
                    completed_iterations=len(iterations),
                    search_signature_sha256=hashlib.sha256(json.dumps(iterations).encode()).hexdigest())
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def summarize(records, names, seed):
    result = {}
    for name in names:
        roots = []
        for root in dict.fromkeys(r["id"] for r in records):
            row = {}
            for label in ("baseline", name):
                samples = [r for r in records if r["id"] == root and r["engine"] == label]
                row[label] = sum(r["nodes"] for r in samples) * 1e9 / sum(r["wall_ns"] for r in samples)
            ratio = row[name] / row["baseline"]
            roots.append(dict(id=root, nps=row, percent_delta=100*(ratio-1)))
        logratios = [math.log1p(r["percent_delta"]/100) for r in roots]
        pct = lambda logs: 100 * math.expm1(statistics.mean(logs))
        rng = random.Random(seed)
        boots = sorted(pct(rng.choices(logratios, k=len(roots))) for _ in range(10000))
        same = sum(a["search_signature_sha256"] == b["search_signature_sha256"] and a["bestmove"] == b["bestmove"]
                   for a in records if a["engine"] == "baseline"
                   for b in records if b["engine"] == name and (a["id"], a["pass"]) == (b["id"], b["pass"]))
        result[name] = dict(n_roots=len(roots), root_geomean_nps_delta_percent=pct(logratios),
                            root_bootstrap_95_percent=[boots[249], boots[9749]],
                            signatures_matching_baseline=same, comparisons=len(roots)*2, per_root=roots)
    return result


async def run(a):
    plan = json.loads(a.plan.read_text())
    engines = {"baseline": a.baseline, "candidate": a.candidate}
    if a.control:
        engines["unchanged_header"] = a.control
    if (sha(a.baseline), sha(a.candidate)) != (plan["baseline_sha256"], plan["candidate_sha256"]):
        raise ValueError("binary hashes do not match frozen match plan")
    allowed = sorted(os.sched_getaffinity(0))
    if a.cpu is not None and a.cpu not in allowed:
        raise ValueError("CPU is not permitted by current affinity")
    roots = plan["openings"]
    if not roots or len({r["id"] for r in roots}) != len(roots):
        raise ValueError("expected unique frozen roots")
    records = []
    for p in range(2):
        for idx, r in enumerate(roots):
            if not r["moves"] or any(not re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", m) for m in r["moves"]):
                raise ValueError("malformed frozen opening")
            names = list(engines)
            k = idx % len(names)
            order = names[k:] + names[:k]
            if p:
                order.reverse()
            for slot, label in enumerate(order):
                sample = await asyncio.wait_for(search(engines[label], r["moves"], a.nodes, a.hash_mb, a.cpu),
                                                timeout=120)
                records.append(dict(id=r["id"], **{"pass": p+1}, slot=slot+1, engine=label, **sample))
    report = dict(plan_sha256=sha(a.plan), hashes={k:sha(v) for k,v in engines.items()},
                  configuration=dict(nodes=a.nodes, hash_mb=a.hash_mb, threads=1, passes=2, cpu=a.cpu,
                                     process="fresh per search", cpu_affinity_parent=allowed,
                                     machine=platform.machine(), kernel=platform.release(), seed=a.seed,
                                     order="rotated across roots and reversed per root on the second pass",
                                     timing="monotonic go to bestmove; excludes spawn, UCI option setup, position setup",
                                     interval="10000 whole-root bootstrap resamples, paired geomean throughput ratio",
                                     caveat="Shared host, core affinity not exclusive; same input may produce different search trees. Not a speed guarantee or Elo test."),
                  comparisons=summarize(records,list(engines)[1:],a.seed), searches=records)
    with a.out.open("x") as f:
        json.dump(report,f,indent=2)
        f.write("\n")
    for label,r in report["comparisons"].items():
        print(label, r["root_geomean_nps_delta_percent"],r["root_bootstrap_95_percent"],
              f'{r["signatures_matching_baseline"]}/{r["comparisons"]} matched search signatures')


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for s in ("baseline","candidate","plan","out"):
        p.add_argument("--"+s,type=Path,required=True)
    p.add_argument("--control",type=Path,help="optional engine compiled with unchanged weights header")
    p.add_argument("--nodes",type=int,default=250000)
    p.add_argument("--hash-mb",type=int,default=16)
    p.add_argument("--cpu",type=int)
    p.add_argument("--seed",type=int,default=192307)
    a=p.parse_args()
    if a.nodes<=0 or a.hash_mb<=0 or a.out.exists():
        p.error("specify positive limits and a fresh output path")
    asyncio.run(run(a))


if __name__ == "__main__":
    main()
