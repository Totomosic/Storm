#!/usr/bin/env python3
"""Independent Storm classical trace audit. Run with --help for build options.

Default: build uninstrumented Storm::Evaluate, baseline tracer, and both binaries
again with one deterministic nonzero perturbation of every coefficient. Temporary
builds never change Storm's sources. These are correctness fixtures, not evidence
about playing strength. Requires python-chess, numpy, scipy and the normal build
dependencies. --quick only checks baseline trace/features/gradient (no rebuild
when --trace is supplied). Golden scores are from commit 52415e1, search's
Evaluate(), converted to a White view; not parsed from UCI's undamped 'eval'.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile

import chess
import numpy as np

import train


HERE = Path(__file__).resolve().parent


def require(condition, message):
    if not condition:
        raise ValueError(message)


def positions(walks):
    examples = []
    for line in (HERE/"fixtures/positions.tsv").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        name, draw, fen = line.split("\t")
        require(chess.Board(fen).is_valid(), "illegal fixture: " + name)
        examples.append((name, fen, bool(int(draw))))
    base = list(examples)
    for name, fen, draw in base:
        examples.append((name + "_mirror", chess.Board(fen).mirror().fen(), draw))
    # Test direct-map cache reuse after other positions, not just blind repetitions.
    for ix in (8, 9, 10, 8, 10, 9):
        examples.append(base[ix])
    rng = random.Random(872213)
    for game in range(walks):
        b = chess.Board()
        for ply in range(112):
            moves = sorted(b.legal_moves, key=lambda m: m.uci())
            if not moves:
                break
            b.push(rng.choice(moves))
            if (ply % 4) == 3:
                examples.append((f"walk-{game}-{ply+1}", b.fen(), None))
    return examples


def independent_features(board):
    """All v1 feature counts from legal chess geometry, with no Storm code."""
    result = {}
    for col in (chess.WHITE, chess.BLACK):
        own = board.pieces(chess.PAWN, col)
        enemy = board.pieces(chess.PAWN, not col)
        forbidden = set(own) | {board.king(col)}
        for sq in enemy:
            forbidden.update(board.attacks(sq))
        def rel_rank(sq):
            return chess.square_rank(sq) if col else 7-chess.square_rank(sq)
        counts = Counter()
        for sq, p in board.piece_map().items():
            if p.color != col:
                continue
            name = chess.piece_name(p.piece_type)
            counts["psqt." + name + "." + chess.square_name(sq if col else chess.square_mirror(sq))] += 1
            if p.piece_type not in (chess.PAWN, chess.KING):
                attacks = board.attacks(sq) & board.pin(col, sq)
                counts[f"mobility.{name}.{len(set(attacks) - forbidden)}"] += 1
            if p.piece_type == chess.PAWN:
                f, r = chess.square_file(sq), rel_rank(sq)
                neighbours = [t for t in own if abs(chess.square_file(t)-f) == 1]
                doubled = any(chess.square_file(t) == f and rel_rank(t) > r for t in own)
                stopped = any(abs(chess.square_file(t)-f) <= 1 and rel_rank(t) > r for t in enemy)
                counts["pawn.isolated"] += int(not neighbours)
                counts["pawn.doubled"] += int(doubled)
                if (doubled or stopped) and any(rel_rank(t) in (r, r-1) for t in neighbours):
                    counts["pawn.supported_nonpasser"] += r
        for name, coeff in counts.items():
            if coeff:
                for stage in ("mg", "eg"):
                    result.setdefault(name+"."+stage, [0, 0])[0 if col else 1] = coeff
    return result


def totals(trace, weights, stage_by_id):
    result = list(trace["totals"])
    for i, wc, bc in trace["features"]:
        offset = stage_by_id[i]
        result[offset] += wc * weights[i]
        result[offset + 2] += bc * weights[i]
    return result


def scalar_score(t, score_totals, exact):
    """Follow the actual side-to-move path incl. three C++ truncations."""
    if t["forced_draw"]:
        return 0
    wm, we, bm, be = score_totals
    def eg(v):
        if not v:
            return 0
        return (1 if v > 0 else -1) * max(0, abs(v) + t["initiative"])
    div = (lambda n, d: int(n/d)) if exact else (lambda n, d: n/d)
    raw = div((t["stage_max"]-t["stage"])*(wm-bm) + t["stage"]*(eg(we)-eg(be)), t["stage_max"])
    stm = t["stm"]
    value = div(div((stm*raw + t["tempo"])*3, 4)*t["time_scale"], 100)
    return stm * max(-t["limit"], min(t["limit"], value))


def run_rows(binary, fens, parser):
    output = subprocess.run([str(binary.resolve())], input="\n".join(fens)+"\n",
                            stdout=subprocess.PIPE, text=True, check=True).stdout.splitlines()
    require(len(output) == len(fens), f"{binary}: {len(output)} replies for {len(fens)} FENs")
    return [parser(line) for line in output]


def schema(binary):
    return json.loads(subprocess.check_output([str(binary.resolve()), "--schema"], text=True))


def audit_math(examples, traces, spec):
    fs = spec["features"]
    require(len({f["name"] for f in fs}) == len(fs), "duplicate schema feature name")
    name = [f["name"] for f in fs]
    stages = [int(f["stage"] == "eg") for f in fs]
    builder = train.Builder(spec)
    groups, source_game_counts = {}, Counter()
    meta = []
    used = set()
    # Fixed, explicitly artificial labels used ONLY to check the objective.
    for ix, ((tag,fen,draw), t) in enumerate(zip(examples,traces)):
        actual = {name[i]:[wc, bc] for i,wc,bc in t["features"]}
        board = chess.Board(fen)
        expected = independent_features(board)
        if actual != expected:
            differs = {key: (actual.get(key), expected.get(key)) for key in actual.keys() | expected.keys()
                       if actual.get(key) != expected.get(key)}
            raise ValueError(f"{tag}: native vs independent feature differences: {differs}")
        used.update(i for i,_,_ in t["features"])
        require(t["time_scale"] == max(0, 100-board.halfmove_clock), f"{tag}: halfmove")
        require(t["stm"] == (1 if board.turn else -1), f"{tag}: turn")
        if draw is not None:
            require(t["forced_draw"] == draw, f"{tag}: draw flag")
        require(scalar_score(t, t["totals"], True) == t["white_cp"], f"{tag}: scalar baseline")
        # Two sources, unbalanced game lengths, and non-equal source shares.
        game = (ix // 3) if ix < 15 else ix
        src = "strong_engine" if game % 3 == 1 else "storm_selfplay"
        y = [0., .5, 1.][game % 3] if game < 3 else [1., 0., .5][game % 3]
        key = (src, game)
        if key not in groups:
            groups[key] = 0
            source_game_counts[src] += 1
        groups[key] += 1
        meta.append((src, game, y))
        builder.add(dict(fen=fen,source=src,outcome=y,split="train",game_id=str(game),opening_group=str(game)), t)
    split = builder.finish()
    n = len(fs)
    # Non-integral test point avoids landing precisely on an initiative hinge.
    rng = random.Random(932)
    d = np.array([rng.uniform(-1.9, 1.9) for _ in range(n)])
    share, k, l2 = .37, 1.2, 1e-8
    def reference(vector):
        loss = 0.
        for t, (src, game, y) in zip(traces,meta):
            cp = scalar_score(t, totals(t,vector,stages), False)
            p = 1. / (1.+10.**(-k*cp/400.))
            mass = (share if src == "strong_engine" else 1-share)/groups[src,game]/source_game_counts[src]
            loss += mass*(p-y)**2
        return loss+l2*sum(x*x for x in vector)
    loss, grad = split.loss_gradient(d,k,share,l2)
    require(abs(loss-reference(d)) < 1e-11, "independent expected-score objective")
    probes = []
    for family in ("psqt.", "mobility.", "pawn."):
        for stage in ("mg","eg"):
            candidates = [i for i in sorted(used) if name[i].startswith(family) and fs[i]["stage"]==stage]
            require(candidates, f"no gradient support: {family}/{stage}")
            probes.extend(sorted(candidates, key=lambda i:abs(grad[i]), reverse=True)[:3])
    errors = []
    for i in probes:
        plus,minus = d.copy(),d.copy()
        plus[i] += 1e-4
        minus[i] -= 1e-4
        numeric = (reference(plus)-reference(minus))/2e-4
        errors.append(abs(grad[i]-numeric))
    require(max(errors) < 1e-8, f"independent gradient error: {max(errors)}")
    return split, stages, {"active_features":len(used), "tested_gradient_coordinates":len(errors),
                            "max_abs_gradient_error":float(max(errors))}


def audit_dataset(path, baseline, spec, original=None):
    """Independent audit of prepared JSONL boundaries; not a PGN provenance substitute."""
    seen, games, groups, counts = {}, {}, {}, Counter()
    fens = []
    with path.open() as inp:
        for ix, line in enumerate(inp, 1):
            row = json.loads(line)
            b = chess.Board(row["fen"])
            require(b.is_valid(), f"illegal corpus FEN at {ix}")
            fens.append(row["fen"])
            key = min(b.epd(), b.mirror().epd())  # exclude clocks, normalize legal-only EP
            split, source, gid, group = (row[k] for k in ("split", "source", "game_id", "opening_group"))
            require(split in ("train","validation","test"), f"invalid split at {ix}")
            require(source in ("storm_selfplay","strong_engine"), f"invalid source at {ix}")
            require(row["outcome"] in (0., .5, 1.) and type(row["outcome"]) in (float,int), f"bad outcome at {ix}")
            require(key not in seen, f"reused position/mirror on lines {seen.get(key)}, {ix}")
            seen[key] = ix
            game_metadata = (group, split, source, row["outcome"])
            require(games.setdefault(gid,game_metadata) == game_metadata, f"inconsistent game metadata at {ix}")
            require(groups.setdefault(group,split) == split, f"opening overlap at {ix}")
            counts[split] += 1
    require(len(counts) == 3, "prepared corpus is missing one or more partitions")
    names = [f["name"] for f in spec["features"]]
    used = set()
    for start in range(0, len(fens), 256):
        batch = fens[start:start+256]
        trace = run_rows(baseline,batch,json.loads)
        if original:
            require(run_rows(original,batch,int) == [t["white_cp"] for t in trace], "original corpus CP mismatch")
        for fen, t in zip(batch, trace):
            require(t["fen"] == fen, "out-of-order corpus trace")
            found = {names[j]:[wc,bc] for j,wc,bc in t["features"]}
            require(found == independent_features(chess.Board(fen)), f"corpus feature geometry mismatch: {fen}")
            used.update(found)
    return {"rows_by_split":dict(counts), "games":len(games), "opening_groups":len(groups),
            "active_features":len(used), "feature_geometry_mismatches":0,
            "original_cp_checked":bool(original),
            "reused_normalized_positions":0, "cross_split_games":0, "cross_split_opening_groups":0}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--trace", type=Path, help="reuse ordinary baseline instrumentation")
    p.add_argument("--original-probe", type=Path, help="additional pre-change Storm::Evaluate comparator")
    p.add_argument("--probe", type=Path, help="reuse baseline non-trace production comparator")
    p.add_argument("--spdlog", type=Path)
    p.add_argument("--dataset", type=Path, help="also audit prepared JSONL split, game and normalized-FEN boundaries")
    p.add_argument("--quick", action="store_true", help="skip rebuilt default and perturbed candidates")
    p.add_argument("--walks", type=int, default=4, help="number of 112-ply seeded legal walks")
    p.add_argument("-j", type=int, default=2)
    args = p.parse_args()
    require(args.walks >= 0 and args.j >= 1, "invalid walks or parallel jobs")
    cases = positions(args.walks)
    fens = [fen for _,fen,_ in cases]
    with tempfile.TemporaryDirectory(prefix="storm-texel-verification-") as temp:
        directory = Path(temp)
        def build(target, tag, header=None):
            out = directory/tag
            cmd = [sys.executable,str(HERE/"build.py"),"--target",target,"--output",str(out),"-j",str(args.j)]
            if target == "probe":
                cmd += ["--main", str(HERE/"fixtures/production_eval.cpp")]
            if args.spdlog:
                cmd += ["--spdlog", str(args.spdlog)]
            if header:
                cmd += ["--weights",str(header)]
            subprocess.run(cmd, check=True)
            return out
        baseline = args.trace or build("trace","baseline")
        spec = schema(baseline)
        trace = run_rows(baseline,fens,json.loads)
        split, stages, report = audit_math(cases,trace,spec)
        if args.dataset:
            report["prepared_corpus_audit"] = audit_dataset(args.dataset,baseline,spec,args.original_probe)
        previous = {}
        for t in trace:
            require(previous.setdefault(t["fen"], t) == t, "non-repeatable warm-cache trace")
        values = [t["white_cp"] for t in trace]
        by_name = {n:v for (n,_,_),v in zip(cases,values)}
        for n, value in by_name.items():
            if n.endswith("_mirror"):
                require(value == -by_name[n[:-7]], f"mirrored evaluation sign: {n}")
        require(by_name["white_advantage"] > by_name["black_to_move"] > 0, "tempo/white outcome direction")
        for name, cp in (ln.split() for ln in (HERE/"fixtures/baseline_cp.tsv").read_text().splitlines()
                         if ln and not ln.startswith("#")):
            require(by_name[name] == int(cp), f"pre-change golden mismatch: {name}")
        if args.original_probe:
            require(run_rows(args.original_probe,fens,int)==values, "pre-change full-sample production mismatch")
        report.update(positions=len(cases), unique_fens=len(set(fens)), prechange_golden_mismatches=0,
                      independent_feature_rows_mismatched=0, prechange_full_sample_checked=bool(args.original_probe))
        if not args.quick:
            native = args.probe or build("probe","normal")
            require(run_rows(native,fens,int) == values, "normal production/tracer mismatch")
            fs = spec["features"]
            rng = random.Random(774201)
            # Independent, signed changes across ALL entries of BOTH stages.
            delta = np.array([rng.choice(tuple(range(-24,0))+tuple(range(1,25))) for _ in fs])
            rounded = np.array([f["default"] for f in fs]) + delta
            header = directory/"candidate.h"
            train.write_header(header, rounded)
            candidate = build("trace","candidate-trace",header)
            probe = build("probe","candidate-normal",header)
            cs = schema(candidate)
            require([f["default"] for f in cs["features"]]==rounded.tolist(), "candidate export mismatch")
            changed = run_rows(candidate,fens,json.loads)
            native_cp = run_rows(probe,fens,int)
            python_cp = split.scores(delta,exact=True).tolist()
            for i,(t,q,a,b) in enumerate(zip(trace,changed,native_cp,python_cp)):
                want = totals(t,delta,stages)
                require(want == q["totals"], f"{cases[i][0]}: candidate component totals {want} != {q['totals']}")
                require(q["features"] == t["features"], f"{cases[i][0]}: candidate changed activations")
                require(scalar_score(t,want,True) == a == b == q["white_cp"], f"{cases[i][0]}: candidate CP parity")
            count = sum(a != b for a,b in zip(values,python_cp))
            require(count > 0, "vacuous perturbation: no evaluation changed")
            if args.dataset:
                # Stream the same perturbation through the prepared corpus as well,
                # without reading labels into the mathematical forward pass.
                changed_count = 0
                def batch_check(batch):
                    reference = run_rows(baseline,batch,json.loads)
                    candidate_rows = run_rows(candidate,batch,json.loads)
                    cp = run_rows(probe,batch,int)
                    different = 0
                    for old,new,actual in zip(reference,candidate_rows,cp):
                        predicted = totals(old,delta,stages)
                        require(predicted == new["totals"], f"corpus candidate totals mismatch: {old['fen']}")
                        require(scalar_score(old,predicted,True) == new["white_cp"] == actual,
                                f"corpus candidate CP mismatch: {old['fen']}")
                        different += int(old["white_cp"] != actual)
                    return different
                batch = []
                with args.dataset.open() as inp:
                    for line in inp:
                        batch.append(json.loads(line)["fen"])
                        if len(batch) == 256:
                            changed_count += batch_check(batch)
                            batch.clear()
                if batch:
                    changed_count += batch_check(batch)
                report["prepared_corpus_audit"].update(perturbed_cp_mismatches=0,
                        perturbed_totals_mismatches=0, perturbed_changed_cp=changed_count)
            report.update(changed_integer_weights=len(delta), positions_with_changed_cp=count,
                          perturbed_component_total_mismatches=0, perturbed_white_cp_mismatches=0,
                          baseline_native_white_cp_mismatches=0)
        print(json.dumps(report,sort_keys=True))


if __name__ == "__main__":
    main()
