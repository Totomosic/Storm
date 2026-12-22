"""Holdout firewall and immutable-model scoring; no production test outcomes used."""
import argparse
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import score_frozen
from test_train import SCHEMA, make
import train


class FrozenScoring(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.p=Path(t.name)
        self.rows=[make(i,src,split,outcome=(0.5 if split=="test" else 1),stage=0,time_scale=100)
                   for split in train.SPLITS for src in train.SOURCES for i in range(3)]
        self.ds=self.p/"dataset";self.tr=self.p/"traces";self.sc=self.p/"schema"
        self.write(self.ds,[m for m,_ in self.rows])
        self.write(self.tr,[t for _,t in self.rows])
        self.sc.write_text(json.dumps(SCHEMA))

    @staticmethod
    def write(path,rows):
        path.write_text("".join(json.dumps(x)+"\n" for x in rows))

    def fit(self,out,dev=True,ds=None,extra=(),binary=None):
        args=["train.py","--dataset",str(ds or self.ds),"--out-dir",str(out),"--epochs","6","--k","1",
              "--strong-share",".37","--bootstrap","0"]
        args+=["--trace-bin",str(binary)] if binary else ["--schema",str(self.sc),"--traces",str(self.tr)]
        if dev:args+=["--validation-only"]
        with patch.object(sys,"argv",args+list(extra)),redirect_stdout(io.StringIO()):
            train.main()
        return json.loads((out/"report.json").read_text())

    def args(self,dev):
        return argparse.Namespace(dataset=self.ds,trace_bin=None,traces=self.tr,schema=self.sc,
              weights=dev/"weights.json",lock=dev/"model.lock.json",lock_sha256=train.file_sha(dev/"model.lock.json"))

    def test_poisoned_or_absent_labels_same_model_no_test_metrics(self):
        normal=self.p/"normal";r0=self.fit(normal)
        ds=self.p/"blinded"
        for change in ("missing","poison"):
            rows=[dict(m) for m,_ in self.rows]
            for m in rows:
                if m["split"]=="test":
                    if change=="missing":del m["outcome"]
                    else:m["outcome"]={"intentionally":"not a number"}
            self.write(ds,rows)
            dev=self.p/change
            r=self.fit(dev,ds=ds,extra=("--sealed-dataset-sha256",train.file_sha(self.ds)))
            self.assertEqual(r["splits"],r0["splits"])
            self.assertEqual(set(r["splits"]),{"train","validation"})
            self.assertEqual((dev/"weights.json").read_bytes(),(normal/"weights.json").read_bytes())
            self.assertEqual((r["k"],r["history"]), (r0["k"],r0["history"]))
            frozen=score_frozen.score(self.args(dev))
            self.assertEqual(frozen["strong_share"],.37)

    def test_frozen_exact_matches_legacy_and_no_model_fitting(self):
        dev=self.p/"dev";self.fit(dev)
        old=self.fit(self.p/"old",False)["splits"]["test"]
        for section in [old["mix"],*old["source"].values()]:
            del section["candidate_continuous_brier"]
        with patch.object(train,"calibrate",side_effect=AssertionError("no refitting")), \
             patch.object(train,"optimize",side_effect=AssertionError("no re-selection")):
            res=score_frozen.score(self.args(dev))
        self.assertEqual(res["splits"],{"test":old})
        out=self.p/"test-release.json";score_frozen.publish_new(out,res)
        with self.assertRaises(FileExistsError):score_frozen.publish_new(out,{"replacement":True})

    def test_pins_reject_source_weights_schema_traces_and_lock_substitution(self):
        dev=self.p/"dev";self.fit(dev);a=self.args(dev)
        for path in (a.weights,a.lock,self.sc,self.tr,self.ds):
            with self.subTest(path=path):
                original=path.read_bytes()
                if path==self.ds:
                    rows=[dict(m) for m,_ in self.rows]
                    rows[-1]["source"]="storm_selfplay";self.write(path,rows)
                else:path.write_bytes(original+b"\n")
                with self.assertRaisesRegex(ValueError,"digest mismatch"):score_frozen.score(a)
                path.write_bytes(original)
        a.lock_sha256="00"*32
        with self.assertRaisesRegex(ValueError,"model lock digest mismatch"):score_frozen.score(a)

    def test_redacted_external_dataset_commitment_cannot_change_other_fields(self):
        dev=self.p/"dev";altered=self.p/"altered"
        rows=[dict(m) for m,_ in self.rows]
        rows[-1]["source"]="storm_selfplay";self.write(altered,rows)
        self.fit(dev,extra=("--sealed-dataset-sha256",train.file_sha(altered)))
        a=self.args(dev);a.dataset=altered
        with self.assertRaisesRegex(ValueError,"roster"):score_frozen.score(a)

    def test_dev_and_frozen_feed_disjoint_fens_to_native_executable(self):
        binary=self.p/"native";seen=self.p/"seen"
        byfen={m["fen"]:t for m,t in self.rows}
        binary.write_text(f"#!{sys.executable}\nimport sys,json\n"
                          f"lookup={byfen!r}\n"
                          f"if '--schema' in sys.argv: print(json.dumps({SCHEMA!r}));sys.exit(0)\n"
                          f"with open({str(seen)!r},'w') as f:\n"
                           " for line in sys.stdin:\n  f.write(line);print(json.dumps(lookup[line.rstrip()]))\n")
        binary.chmod(0o755)
        dev=self.p/"dev";self.fit(dev,binary=binary)
        self.assertEqual(seen.read_text().splitlines(),[m["fen"] for m,_ in self.rows if m["split"]!="test"])
        a=self.args(dev);a.trace_bin=binary;a.traces=None;a.schema=None
        score_frozen.score(a)
        self.assertEqual(seen.read_text().splitlines(),[m["fen"] for m,_ in self.rows if m["split"]=="test"])

    def test_unselected_cached_trace_not_deserialized_or_scored(self):
        rows=[json.dumps(t) if m["split"]!="test" else "not JSON: protected test trace" for m,t in self.rows]
        self.tr.write_text("\n".join(rows)+"\n")
        self.assertNotIn("test",self.fit(self.p/"native")["splits"])
        # Cross-split grouping is still checked even with hidden labels.
        rows=[dict(m) for m,_ in self.rows]
        rows[-1]["opening_group"]=rows[0]["opening_group"];del rows[-1]["outcome"]
        self.write(self.ds,rows)
        with self.assertRaises(SystemExit):
            self.fit(self.p/"leak")


if __name__=="__main__":
    unittest.main()
