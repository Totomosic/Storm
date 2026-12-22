#!/usr/bin/env python3
"""Release only final test metrics for one externally precommitted integer model.

Select experiments using train.py --validation-only. Before reading test metrics,
record the selected model.lock.json SHA256 in an independent write-once record.
This scorer accepts no tuning knobs; K, weights, source weighting and interval
settings must match the lock. It verifies the full labelled dataset byte digest,
label-blind roster, trace inputs and schema. Native traces cover test FENs only.
Cached traces must match the original full-roster trace file byte for byte.

Use one new --out path per authorized final release. Never compare several models
on the same held-out test set and call that an unbiased estimate. An exclusive
output and a pinned digest guard accidental substitution, not deliberate reuse of
a local data file. Outcome loss is not playing strength.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile

import numpy as np

import train


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def locked_json(path,digest,what):
    require(train.valid_sha(digest),f"invalid {what} SHA256")
    raw = path.read_bytes()
    require(hashlib.sha256(raw).hexdigest()==digest,f"{what} digest mismatch")
    return json.loads(raw)


def score(args):
    lock = locked_json(args.lock,args.lock_sha256,"model lock")
    require(lock.get("version")==1 and lock.get("purpose")=="frozen integer model for test-only evaluation",
            "unsupported model lock")
    weights = locked_json(args.weights,lock["weights_sha256"],"weights")
    require(weights["version"]==1 and weights["schema_sha256"]==lock["schema_sha256"] and
            train.schema_sha(weights["schema"])==lock["schema_sha256"],"saved feature schema mismatch")
    default = train.schema_info(weights["schema"])
    raw = weights["rounded"]
    require(isinstance(raw,list) and len(raw)==len(default) and all(type(x) is int for x in raw),
            "not a full integer weight vector")
    bound = train.checked_int(lock["max_delta"])
    require(0<=bound<=64 and all(abs(x-int(b))<=bound for x,b in zip(raw,default)),
            "integer weights exceed locked bounds")
    delta = np.asarray(raw,dtype=np.int64)-default
    k = lock["k"]; share = lock["strong_share"]
    require(type(k) in (int,float) and math.isfinite(k) and 0<k<=10 and
            type(share) in (int,float) and 0<=share<=1,"invalid calibration or source mix")
    bootstrap = train.checked_int(lock["bootstrap"]); seed = train.checked_int(lock["seed"])
    require((bootstrap==0 or 100<=bootstrap<=10000) and seed>=0,"invalid interval settings")
    pinned_inputs = dict(lock["trace_inputs"],dataset_sha256=lock["dataset_sha256"])
    before = train.input_hashes(args)
    require(before==pinned_inputs,"dataset or trace input digest mismatch")
    require(train.roster_sha(args.dataset)==lock["roster_sha256_without_test_labels"],
            "dataset differs from locked development roster beyond test labels")

    schema,parts = train.load(args,("test",))
    require(train.schema_sha(schema)==lock["schema_sha256"],"native/current feature schema mismatch")
    test=parts["test"]
    # Fail closed, rather than renormalizing an absent source's intended mass.
    test.mix(share)
    settings=argparse.Namespace(strong_share=share,bootstrap=bootstrap,seed=seed)
    metrics=train.split_report(test,default,delta,k,settings,rounded_only=True)
    require(train.input_hashes(args)==before,"dataset or trace input changed during scoring")
    return {"version":1,"role":"final test-only release for a precommitted rounded model",
            "locked_model_sha256":args.lock_sha256,"weights_sha256":lock["weights_sha256"],
            "schema_sha256":lock["schema_sha256"],"verified_inputs":before,
            "development_report_sha256":lock["development_report_sha256"],
            "selected_epoch":lock["selected_epoch"],"k":k,"strong_share":share,"bootstrap":bootstrap,
            "seed":seed,"metric":"per-game balanced within source; fixed source-mix expected-score Brier",
            "splits":{"test":metrics}}


def publish_new(path,obj):
    # Atomically publish a complete report and refuse replacement, even on a race.
    path.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.NamedTemporaryFile("w",dir=path.parent,prefix=".frozen-",delete=False) as f:
        tmp=Path(f.name)
    try:
        with tmp.open("w") as f:
            json.dump(obj,f,indent=2,sort_keys=True,allow_nan=False);f.write("\n")
            f.flush();os.fsync(f.fileno())
        os.link(tmp,path)
    finally:
        tmp.unlink()


def main():
    p=argparse.ArgumentParser(description=__doc__,formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--lock",type=Path,required=True,help="chosen model.lock.json")
    p.add_argument("--lock-sha256",required=True,help="externally recorded digest, fixed before opening test outcomes")
    p.add_argument("--weights",type=Path,required=True,help="selected development weights.json")
    p.add_argument("--dataset",type=Path,required=True,help="unblinded canonical dataset, with the locked byte digest")
    p.add_argument("--trace-bin",type=Path,help="same native baseline trace binary used in development")
    p.add_argument("--schema",type=Path,help="same saved schema, used with --traces instead of --trace-bin")
    p.add_argument("--traces",type=Path,help="same full-roster trace JSONL, aligned to --dataset")
    p.add_argument("--out",type=Path,required=True,help="new, exclusive final report; never overwritten")
    args=p.parse_args()
    try:
        require(not args.out.exists(),"final report already exists")
        result=score(args)
        publish_new(args.out,result)
        print(f"frozen test report={args.out} SHA256={train.file_sha(args.out)}")
    except (ValueError,KeyError,TypeError,OSError,train.subprocess.CalledProcessError) as err:
        p.exit(2,f"score_frozen: {err}\n")


if __name__=="__main__":
    main()
