#!/usr/bin/env python3
"""Tune Storm's classical MG/EG constants to final White game scores (1, ½, 0).

Full-batch sparse Adam on Brier loss + l2 * sum((weight-default)**2).
Each source gets its requested share, each game in that source equal weight,
and each position in a game equal weight. The fixed model predicts *expected
score*, not separate win/draw/loss probabilities. K is fitted to the integer
baseline on training games only, then frozen. Validation selects an epoch by
its exact ROUND-TO-INTEGER model loss, with the unchanged engine eligible.
Test outcomes never participate in calibration, optimization or selection.
For development ALWAYS pass --validation-only: only train/validation are traced,
materialized and reported. The default additionally reports test metrics for
legacy pilot reproduction. Pin the chosen model.lock.json digest externally
before a separate score_frozen.py invocation releases final test metrics.

Requires numpy and scipy. No engine, source file or game record is modified.
Each dataset JSONL record supplies fen, outcome, game_id, opening_group, split
and source. Trace input is FEN-matched row-by-row, never silently realigned.
"""

import argparse
from array import array
from collections import Counter, defaultdict
from contextlib import contextmanager
import hashlib
from itertools import zip_longest
import json
from pathlib import Path
import subprocess
import tempfile

import numpy as np
from scipy.sparse import csr_matrix
from scipy.special import expit

SOURCES = ("storm_selfplay", "strong_engine")
SPLITS = ("train", "validation", "test")
LOG10_OVER_400 = np.log(10.0) / 400.0


def checked_int(x):
    if type(x) is not int:
        raise ValueError(f"expected an integer, got {x!r}")
    return x


def schema_info(schema):
    if schema.get("version") != 1:
        raise ValueError("unsupported trace schema version")
    features = schema["features"]
    if not features:
        raise ValueError("empty feature schema")
    for i, f in enumerate(features):
        if checked_int(f["id"]) != i or f["stage"] not in ("mg", "eg"):
            raise ValueError(f"invalid feature id/stage at {i}")
        checked_int(f["default"])
        if not isinstance(f["name"], str) or not f["name"]:
            raise ValueError("empty feature name")
    return np.array([f["default"] for f in features], dtype=np.int64)


class Builder:
    """Incrementally assemble one split, in CSR order with no dense feature table."""

    def __init__(self, schema):
        self.n = len(schema_info(schema))
        self.eg = [int(f["stage"] == "eg") for f in schema["features"]]
        self.cols = [array("i") for _ in range(4)]
        self.coeffs = [array("i") for _ in range(4)]
        self.offsets = [array("q", [0]) for _ in range(4)]
        self.trace = defaultdict(list)
        self.meta = defaultdict(list)

    def add(self, m, t):
        if t["fen"] != m["fen"]:
            raise ValueError(f"trace/dataset FEN mismatch: {m['fen']!r} != {t['fen']!r}")
        if type(m["outcome"]) not in (int, float) or m["outcome"] not in (0, 0.5, 1):
            raise ValueError("outcome must be the final White game score: 0, 0.5, or 1")
        if m["source"] not in SOURCES or m["split"] not in SPLITS:
            raise ValueError("unknown source or split")
        if any(not isinstance(m[k], str) or not m[k].strip() for k in ("game_id", "opening_group", "fen")):
            raise ValueError("missing game_id, opening_group or FEN")
        for k in ("stage", "stage_max", "initiative", "stm", "time_scale", "tempo", "limit", "white_cp"):
            self.trace[k].append(checked_int(t[k]))
        if (not 0 <= t["stage"] <= t["stage_max"] or t["stage_max"] < 1 or
                t["stm"] not in (-1, 1) or not 0 <= t["time_scale"] <= 100 or t["limit"] < 1):
            raise ValueError("invalid trace phase, side, clock or bound")
        if type(t["forced_draw"]) is not bool or len(t["totals"]) != 4:
            raise ValueError("invalid forced draw flag or totals")
        self.trace["forced_draw"].append(t["forced_draw"])
        self.trace["totals"].append(tuple(checked_int(x) for x in t["totals"]))
        for k in ("game_id", "opening_group", "outcome", "source"):
            self.meta[k].append(m[k])
        seen = set()
        for i, w, b in t["features"]:
            if not 0 <= checked_int(i) < self.n or i in seen:
                raise ValueError(f"duplicate or unknown feature {i}")
            seen.add(i)
            for side, c in enumerate((w, b)):
                if checked_int(c):
                    slot = side * 2 + self.eg[i]
                    self.cols[slot].append(i)
                    self.coeffs[slot].append(c)
        for offsets, cols in zip(self.offsets, self.cols):
            offsets.append(len(cols))

    def finish(self):
        size = len(self.meta["outcome"])
        if size == 0:
            raise ValueError("empty split; reserve independent train, validation and test games")
        matrices = [csr_matrix((np.asarray(c), np.asarray(j), np.asarray(p)), shape=(size, self.n))
                    for c, j, p in zip(self.coeffs, self.cols, self.offsets)]
        split = Split(matrices, self.trace, self.meta)
        actual = split.scores(np.zeros(self.n, dtype=np.int64), exact=True)
        bad = np.flatnonzero(actual != split.white_cp)
        if len(bad):
            i = bad[0]
            raise ValueError(f"native baseline mismatch at split row {i+1}: {actual[i]} != {split.white_cp[i]}")
        return split


def trunc_div(n, d):
    """Integer division truncated toward zero (Storm/C++, not Python //)."""
    return np.sign(n) * (np.abs(n) // d)


class Split:
    def __init__(self, matrices, trace, meta):
        self.x = matrices
        for name, column in trace.items():
            setattr(self, name, np.asarray(column))
        self.totals = self.totals.T
        self.y = np.array(meta["outcome"], dtype=float)
        self.games = meta["game_id"]
        self.groups = meta["opening_group"]
        self.sources = meta["source"]
        self.source_w = {}
        for source in SOURCES:
            counts = Counter(g for g, s in zip(self.games, self.sources) if s == source)
            if counts:
                self.source_w[source] = np.array([1.0 / len(counts) / counts[g] if s == source else 0.0
                                                  for g, s in zip(self.games, self.sources)])

    def mix(self, strong_share):
        mass = np.zeros(len(self.y))
        for s, share in zip(SOURCES, (1 - strong_share, strong_share)):
            if share:
                if s not in self.source_w:
                    raise ValueError(f"split missing {s}, requested nonzero source share")
                mass += self.source_w[s] * share
        return mass

    def _forward(self, delta, exact):
        delta = np.asarray(delta)
        if exact and not np.issubdtype(delta.dtype, np.integer):
            if not np.all(np.isfinite(delta)) or not np.array_equal(delta, np.rint(delta)):
                raise ValueError("exact path requires integer weights")
            delta = delta.astype(np.int64)
        wm, we, bm, be = [total + x @ delta for total, x in zip(self.totals, self.x)]
        def adjust(v):
            return v + np.sign(v) * np.maximum(self.initiative, -np.abs(v))
        mid = (wm - bm) * (self.stage_max - self.stage)
        end = (adjust(we) - adjust(be)) * self.stage
        if exact:
            # Integer truncation is odd; multiplying by stm to return to White
            # perspective is equivalent to adding a signed tempo before scaling.
            raw = trunc_div(mid + end, self.stage_max) + self.stm * self.tempo
            cp = trunc_div(trunc_div(raw * 3, 4) * self.time_scale, 100)
        else:
            raw = (mid + end) / self.stage_max + self.stm * self.tempo
            cp = raw * 0.75 * self.time_scale / 100.0
        score = np.where(self.forced_draw, 0, np.clip(cp, -self.limit, self.limit))
        return score, cp, we, be

    def scores(self, delta, exact=False):
        return self._forward(delta, exact)[0]

    def loss_gradient(self, delta, k, strong_share, l2):
        """Continuous objective and gradient wrt weight displacements in engine units."""
        mass = self.mix(strong_share)
        score, cp, we, be = self._forward(delta, False)
        slope = LOG10_OVER_400 * k
        p = expit(slope * score)
        err = p - self.y
        loss = mass @ (err**2) + l2 * np.dot(delta, delta)
        g = (2 * mass * err * slope * p * (1-p) * 0.75 * self.time_scale / 100.0
             * (~self.forced_draw) * (np.abs(cp) < self.limit))
        eg = self.stage / self.stage_max
        # Outside initiative's dead zone, the slope is one. At boundaries
        # conventionally choose zero (the positive-initiative jump at zero has
        # no derivative). I=0 is the identity, even at zero.
        def derivative(v):
            return (self.initiative == 0) | ((v != 0) & (np.abs(v) > -self.initiative))
        factors = (1-eg, eg*derivative(we), eg-1, -eg*derivative(be))
        grad = sum(x.T @ (g * f) for x, f in zip(self.x, factors))
        return float(loss), grad + 2*l2*delta


def brier(cp, y, k):
    return (expit(cp * (LOG10_OVER_400*k)) - y)**2


def calibrate(train, share):
    """Bounded, deterministic grid, tie-broken toward 1.0 if unidentifiable."""
    mass = train.mix(share)
    grid = sorted((i / 100 for i in range(10, 401, 5)), key=lambda k: (abs(k-1), k))
    return min(grid, key=lambda k: mass @ brier(train.white_cp, train.y, k))


def round_weights(default, delta):
    # Ties-to-even rounding applied to absolute weights, not displacements.
    return np.rint(default + delta).astype(np.int64)


def optimize(train, val, default, k, args):
    d = np.zeros(len(default))
    first = np.zeros_like(d)
    second = np.zeros_like(d)
    best, best_epoch = d.copy(), 0
    vmass = val.mix(args.strong_share)
    best_loss = float(vmass @ brier(val.white_cp, val.y, k))
    history = [{"epoch": 0, "rounded_validation_brier": best_loss}]
    for epoch in range(1, args.epochs + 1):
        loss, grad = train.loss_gradient(d, k, args.strong_share, args.l2)
        first = .9*first + .1*grad
        second = .999*second + .001*grad**2
        d -= args.rate * (first/(1-.9**epoch)) / (np.sqrt(second/(1-.999**epoch)) + 1e-8)
        np.clip(d, -args.max_delta, args.max_delta, out=d)
        now = val.scores(round_weights(default, d) - default, exact=True)
        score = float(vmass @ brier(now, val.y, k))
        history.append({"epoch": epoch, "train_objective_before_update": loss, "rounded_validation_brier": score})
        if score < best_loss:
            best, best_loss, best_epoch = d.copy(), score, epoch
    return best, best_epoch, history, d


def interval(split, diff, shares, repetitions, seed):
    """Paired percentile interval on an opening-group cluster bootstrap.

    Resampling an opening once brings all its games from both sources.
    Re-normalize the per-source per-game mean before applying the fixed mix.
    Decline a nominal interval with fewer than eight distinct groups per source.
    """
    if repetitions == 0:
        return None
    _, index = np.unique(split.groups, return_inverse=True)
    active = [(s, share) for s, share in shares.items() if share]
    present = np.zeros(int(index.max()) + 1, dtype=bool)
    stats = []
    for s, share in active:
        w = split.source_w[s]
        den = np.bincount(index, weights=w)
        if np.count_nonzero(den) < 8:
            return None
        present |= den != 0
        stats.append((share, np.bincount(index, weights=w*diff), den))
    group_ids = np.flatnonzero(present)
    rng = np.random.default_rng(seed)
    samples = []
    for _ in range(repetitions):
        take = rng.choice(group_ids, len(group_ids), replace=True)
        denominators = [den[take].sum() for _, _, den in stats]
        if min(denominators) > 0:
            samples.append(sum(share*num[take].sum()/d for (share, num, _), d in zip(stats, denominators)))
    if len(samples) < .95*repetitions:
        return None
    return [float(x) for x in np.quantile(samples, [.025, .975])]


def split_report(split, default, d, k, args, rounded_only=False):
    base = brier(split.white_cp, split.y, k)
    rounded = brier(split.scores(round_weights(default, d)-default, exact=True), split.y, k)
    smooth = None if rounded_only else brier(split.scores(d), split.y, k)
    def section(mass, shares):
        mask = mass > 0
        return {"positions": int(mask.sum()), "games": len({g for g, b in zip(split.games, mask) if b}),
                "opening_groups": len({g for g, b in zip(split.groups, mask) if b}),
                "baseline_exact_brier": float(mass @ base), "rounded_exact_brier": float(mass @ rounded),
                **({"candidate_continuous_brier": float(mass @ smooth)} if smooth is not None else {}),
                "rounded_minus_baseline_brier": float(mass @ (rounded-base)),
                "paired_opening_bootstrap_delta_95ci": interval(split, rounded-base, shares, args.bootstrap, args.seed)}
    shares = dict(zip(SOURCES, (1-args.strong_share, args.strong_share)))
    complete = all(not v or k in split.source_w for k, v in shares.items())
    return {"mix": section(split.mix(args.strong_share), shares) if complete else None,
            "source": {s: section(w, {s: 1.0}) for s, w in split.source_w.items()}}


def json_lines(f):
    for n, line in enumerate(f, 1):
        try:
            yield json.loads(line)
        except (ValueError, TypeError) as err:
            raise ValueError(f"invalid JSONL line {n}: {err}") from err


def partition(row):
    split = row["split"]
    if split not in SPLITS:
        raise ValueError("unknown dataset split")
    return split


def selected_rows(args, selected):
    # Group and game metadata is checked across the entire roster. Do not look
    # up an outcome on a partition that the caller did not request.
    game_record, opening_split = {}, {}
    with args.dataset.open() as ds:
        for n, row in enumerate(json_lines(ds), 1):
            split = partition(row)
            game = (split, row["opening_group"], row["source"])
            if split in selected:
                game += (row["outcome"],)
            if game_record.setdefault(row["game_id"],game) != game:
                raise ValueError(f"record {n}: inconsistent split, opening, source or outcome within game")
            if opening_split.setdefault(row["opening_group"],split) != split:
                raise ValueError(f"record {n}: opening group occurs in multiple splits")
            if split in selected:
                yield row


def selected_precomputed(ds, traces, selected):
    # Cached traces align to the complete roster. Skip unrequested lines as
    # opaque bytes/text; do not deserialize or evaluate held-out traces in dev.
    for n,(m,line) in enumerate(zip_longest(json_lines(ds),traces),1):
        if m is None or line is None:
            raise ValueError("dataset/trace length mismatch")
        if partition(m) in selected:
            try:
                yield json.loads(line)
            except ValueError as err:
                raise ValueError(f"invalid trace JSONL line {n}: {err}") from err


@contextmanager
def trace_input(args, selected=SPLITS):
    if not args.trace_bin:
        if args.schema is None or args.traces is None:
            raise ValueError("use --trace-bin BIN, or both --schema FILE and --traces FILE")
        with args.traces.open() as f, args.dataset.open() as ds:
            yield json.loads(args.schema.read_text()), selected_precomputed(ds,f,selected)
        return
    if args.traces or args.schema:
        raise ValueError("--trace-bin and precomputed --schema/--traces are mutually exclusive")
    binary = str(args.trace_bin.resolve())
    schema = json.loads(subprocess.check_output([binary, "--schema"], text=True))
    # Use a seekable stdin file; a pipe writer and reader could deadlock on a large corpus.
    with tempfile.TemporaryFile(mode="w+") as fens:
        with args.dataset.open() as ds:
            for m in json_lines(ds):
                if partition(m) not in selected:
                    continue
                fen = m["fen"]
                if not isinstance(fen, str) or not fen or "\n" in fen or "\r" in fen:
                    raise ValueError("FEN must be one nonempty line")
                fens.write(fen+"\n")
        fens.seek(0)
        with subprocess.Popen([binary], stdin=fens, stdout=subprocess.PIPE, text=True) as proc:
            try:
                yield schema, json_lines(proc.stdout)
                if proc.wait() != 0:
                    raise ValueError("native trace process failed")
            finally:
                if proc.poll() is None:
                    proc.kill()


def load(args, selected=SPLITS):
    with trace_input(args, selected) as (schema, traces):
        builders = {s: Builder(schema) for s in selected}
        for n, (m, t) in enumerate(zip_longest(selected_rows(args,selected), traces), 1):
            try:
                if m is None or t is None:
                    raise ValueError("dataset/trace length mismatch")
                builders[m["split"]].add(m,t)
            except (KeyError, TypeError, ValueError) as err:
                raise ValueError(f"selected record {n}: {err}") from err
        return schema, {s: builder.finish() for s, builder in builders.items()}


def roster_sha(path):
    """Bind every row/order/field, allowing ONLY test outcome to be revealed."""
    h = hashlib.sha256()
    with path.open() as ds:
        for m in json_lines(ds):
            if partition(m) == "test":
                m.pop("outcome",None)
            h.update(json.dumps(m,sort_keys=True,separators=(",",":"),allow_nan=False).encode())
            h.update(b"\n")
    return h.hexdigest()


def input_hashes(args):
    return {field + "_sha256": file_sha(getattr(args,field)) for field in
            ("dataset","trace_bin","traces","schema") if getattr(args,field)}


def schema_sha(schema):
    return hashlib.sha256(json.dumps(schema,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def valid_sha(value):
    return isinstance(value,str) and len(value)==64 and all(c in "0123456789abcdef" for c in value)


def write_header(path, rounded):
    """Candidate-only compile-time header; production weights never overwritten."""
    vals = [checked_int(i.item() if isinstance(i, np.integer) else i) for i in rounded]
    rows = [", ".join(map(str, vals[i:i+16])) + "," for i in range(0, len(vals), 16)]
    path.write_text("#pragma once\nnamespace Storm::TexelCandidate {\ninline constexpr int Weights[] = {\n" +
                    "\n".join(rows) + "\n};\n}\n")


def file_sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024*1024), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--dataset", type=Path, required=True, help="prepared outcome-labelled dataset JSONL")
    p.add_argument("--trace-bin", type=Path, help="native tool that prints --schema and traces stdin FENs")
    p.add_argument("--schema", type=Path, help="frozen trace schema, used with --traces instead of --trace-bin")
    p.add_argument("--traces", type=Path, help="native trace JSONL in the exact order of --dataset")
    p.add_argument("--out-dir", type=Path, required=True, help="write report.json, weights.json and candidate.h here")
    p.add_argument("--validation-only",action="store_true",
                   help="development mode: trace/score train and validation only; write model.lock.json in a fresh directory")
    p.add_argument("--sealed-dataset-sha256",help="validation-only: pre-pinned full labelled dataset digest if test labels are redacted")
    p.add_argument("--epochs", type=int, default=30, help="full-batch Adam passes (0-1000, default 30)")
    p.add_argument("--rate", type=float, default=.75, help="Adam learning rate in raw engine units (default .75)")
    p.add_argument("--l2", type=float, default=1e-5, help="coefficient on sum of squared weight changes")
    p.add_argument("--strong-share", type=float, default=.5, help="strong-engine share of objective (default 0.5)")
    p.add_argument("--k", type=float, help="fix K in 10^(-K*cp/400); default fits 0.10..4.00 to train only")
    p.add_argument("--max-delta", type=int, default=32, help="maximum absolute change per scalar (0-64, default 32)")
    p.add_argument("--bootstrap", type=int, default=1000, help="paired bootstrap draws for interval (0 or 100-10000)")
    p.add_argument("--diagnostic-last-epoch", action="store_true",
                   help="separately export nonzero fixed final epoch for deployment-path diagnostics; never promotes it")
    p.add_argument("--seed", type=int, default=20261222, help="reproducible interval seed (optimizer has no RNG)")
    args = p.parse_args()
    if not (0 <= args.epochs <= 1000 and 0 <= args.max_delta <= 64 and 0 < args.rate <= 32 and
            0 <= args.strong_share <= 1 and 0 < args.l2 <= 1 and (args.k is None or 0 < args.k <= 10) and
            (args.bootstrap == 0 or 100 <= args.bootstrap <= 10000) and args.seed >= 0):
        p.error("invalid epoch count, bound, rate, L2, source mix, K, bootstrap size or seed")
    if args.sealed_dataset_sha256 is not None and (not args.validation_only or not valid_sha(args.sealed_dataset_sha256)):
        p.error("--sealed-dataset-sha256 needs --validation-only and a lowercase SHA256 hex digest")
    try:
        if args.validation_only:
            if args.out_dir.exists() and any(args.out_dir.iterdir()):
                raise ValueError("development export requires a fresh output directory")
            before = input_hashes(args)
            roster = roster_sha(args.dataset)
        schema, splits = load(args, ("train","validation") if args.validation_only else SPLITS)
        default = schema_info(schema)
        k = calibrate(splits["train"], args.strong_share) if args.k is None else args.k
        d, epoch, history, last = optimize(splits["train"], splits["validation"], default, k, args)
        rounded = round_weights(default, d)
        provenance = input_hashes(args)
        if args.validation_only and before != provenance:
            raise ValueError("dataset or trace input changed during development")
        schema_digest = schema_sha(schema)
        report = {"version": 1, "target": "final White game score", "metric": "game-balanced expected-score Brier",
                  "k": k, "k_source": "baseline train grid" if args.k is None else "fixed by caller",
                  "chosen_epoch": epoch, "selection": "minimum exact rounded mixed validation Brier; earliest tie",
                  "history": history, "config": {s: getattr(args, s) for s in
                  ("epochs", "rate", "l2", "max_delta", "strong_share", "bootstrap", "seed")},
                  "schema_sha256": schema_digest, "inputs": provenance, "changed_integer_weights": int(np.sum(rounded != default)),
                  "interpretation": "Predictive loss is not an Elo measurement. Independent paired matches required.",
                  "interval": "paired opening bootstrap; descriptive on train/validation; null if <8 groups/source or disabled",
                  "splits": {s: split_report(sp, default, d, k, args) for s, sp in splits.items()}}
        weights = {"version": 1, "schema_sha256": schema_digest, "schema": schema, "float": (default+d).tolist(),
                   "rounded": rounded.tolist()}
        out = args.out_dir
        out.mkdir(parents=True, exist_ok=True)
        for name, obj in (("report", report), ("weights", weights)):
            (out/(name+".json")).write_text(json.dumps(obj, indent=2, allow_nan=False)+"\n")
        write_header(out/"candidate.h", rounded)
        if args.diagnostic_last_epoch:
            final_rounded = round_weights(default, last)
            n_changed = int(np.count_nonzero(final_rounded != default))
            diagnostic = {
                "role": "fixed final epoch diagnostic only, NOT SELECTED by this export",
                "epoch": args.epochs, "validation_selected_epoch": epoch,
                "same_integer_weights_as_selected": bool(np.array_equal(final_rounded, rounded)),
                "changed_integer_weights": n_changed, "k": k, "schema_sha256": schema_digest,
                "inputs": provenance, "float": (default+last).tolist(), "rounded": final_rounded.tolist(),
                "validation": split_report(splits["validation"], default, last, k, args),
                "interpretation": "Fixed final iteration, never uses test scores. Not a model promotion or strength result."}
            header = out/"diagnostic_last_epoch.h"
            if n_changed:
                write_header(header, final_rounded)
            elif header.exists():
                raise ValueError("no nonzero fixed-epoch header this run; choose a fresh output directory")
            (out/"diagnostic_last_epoch.json").write_text(json.dumps(diagnostic, indent=2, allow_nan=False)+"\n")
        if args.validation_only:
            lock = {"version":1, "purpose":"frozen integer model for test-only evaluation",
                    "dataset_sha256":args.sealed_dataset_sha256 or provenance["dataset_sha256"],
                    "roster_sha256_without_test_labels":roster,
                    "development_dataset_sha256":provenance["dataset_sha256"],
                    "trace_inputs":{k:v for k,v in provenance.items() if k!="dataset_sha256"},
                    "schema_sha256":schema_digest,"weights_sha256":file_sha(out/"weights.json"),
                    "development_report_sha256":file_sha(out/"report.json"),"integer_header_sha256":file_sha(out/"candidate.h"),
                    "k":k,"strong_share":args.strong_share,"bootstrap":args.bootstrap,"seed":args.seed,
                    "selected_epoch":epoch,"max_delta":args.max_delta}
            lock_path = out/"model.lock.json"
            with lock_path.open("x") as f:
                json.dump(lock,f,indent=2,sort_keys=True,allow_nan=False); f.write("\n")
            print(f"development only; freeze chosen model.lock.json SHA256={file_sha(lock_path)} before final scoring")
        print(f"epoch={epoch} K={k:g} changed={report['changed_integer_weights']} report={out/'report.json'}")
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as err:
        p.exit(2, f"train: {err}\n")


if __name__ == "__main__":
    main()
