"""Optimizer invariants. Run python3 -B -m unittest discover -s Scripts/texel -p test_train.py."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

import train

SCHEMA = {"version": 1, "features": [
    {"id": i, "name": f"unit.{i}", "stage": stage, "default": default}
    for i, (stage, default) in enumerate([("mg", 1), ("eg", -4), ("eg", 6), ("mg", 7)])]}


def make(i, source="storm_selfplay", split="train", game_id=None, group=None, outcome=None, **changes):
    # Independent scalar evaluator, including truncation toward zero.
    t = dict(fen=f"fixture {split} {source} {i}", stage=9, stage_max=24, initiative=-8, stm=-1,
             time_scale=61, tempo=10, limit=30000, forced_draw=False, totals=[17, -20, 51, 6],
             features=[[0, 3, 1], [1, 1, -1], [2, 0, 3]])
    t.update(changes)
    wm, we, bm, be = t["totals"]
    def adj(v):
        return v + ((v > 0)-(v < 0))*max(t["initiative"], -abs(v))
    result = int(((wm-bm)*(t["stage_max"]-t["stage"]) + (adj(we)-adj(be))*t["stage"])/t["stage_max"])
    stm_score = (result*t["stm"]+t["tempo"])
    scaled = int(int(stm_score*3/4)*t["time_scale"]/100)
    t["white_cp"] = 0 if t["forced_draw"] else t["stm"] * min(t["limit"], max(-t["limit"], scaled))
    m = dict(fen=t["fen"], source=source, split=split, outcome=(1 if i%2 else .5) if outcome is None else outcome,
             game_id=game_id or t["fen"], opening_group=group or t["fen"])
    return m, t


def build(rows):
    b = train.Builder(SCHEMA)
    for m, t in rows:
        b.add(m, t)
    return b.finish()


class OptimizerTests(unittest.TestCase):
    def test_gradient_including_per_side_initiative_time_taper_bound_and_l2(self):
        sp = build([make(1, totals=[-15, -21, 100, 6]), make(2, totals=[42, 5, -5, 21]),
                    make(3, "strong_engine", initiative=5, totals=[-40, 10, 50, -13], stm=1),
                    make(4, "strong_engine", forced_draw=True), make(5, limit=1), make(6, time_scale=0)])
        d = np.array([-.17, .23, .7, -1.25])
        k, l2, share = 1.4, .005, .37
        # Independent scalar objective; do not differentiate production's own
        # formula against itself. No integers in continuous forward path.
        def objective(x):
            base = [([-15,-21,100,6],-8,-1,61,30000,0),
                    ([42,5,-5,21],-8,-1,61,30000,0), ([-40,10,50,-13],5,1,61,30000,0),
                    ([17,-20,51,6],-8,-1,61,30000,1), ([17,-20,51,6],-8,-1,61,1,0),
                    ([17,-20,51,6],-8,-1,0,30000,0)]
            losses = []
            for i, ((wm,we,bm,be), initiative, stm, clock, limit, draw) in enumerate(base):
                wm += 3*x[0]; bm += x[0]; we += x[1]; be += -x[1]+3*x[2]
                def apply(v):
                    return np.sign(v)*max(0, abs(v)+initiative) if v != 0 else 0
                cp = ((wm-bm)*15/24 + (apply(we)-apply(be))*9/24 + stm*10)*.75*clock/100
                cp = 0 if draw else np.clip(cp,-limit,limit)
                losses.append(((1/(1+10**(-k*cp/400)))-(1 if i%2==0 else .5))**2)
            return (1-share)*np.mean([losses[i] for i in (0,1,4,5)]) + share*np.mean(losses[2:4]) + l2*sum(x*x)
        got, grad = sp.loss_gradient(d,k,share,l2)
        self.assertAlmostEqual(got,objective(d),14)
        for j in range(4):
            h = np.zeros(4); h[j] = .00001
            self.assertAlmostEqual(grad[j], (objective(d+h)-objective(d-h))/(2*h[j]),9)

    def test_source_and_game_balancing(self):
        sp = build([make(1, game_id="a"), make(2, game_id="a"), make(3, game_id="b"),
                    make(4, "strong_engine", game_id="c")])
        np.testing.assert_allclose(sp.mix(.4), [.15,.15,.30,.4])

    def test_rounded_arithmetic(self):
        sp = build([make(1,totals=[-10,-10,40,20],time_scale=99)])
        d = np.array([-5,2,-4,0])
        # Perturbed totals [-25,-8,35,6], EG after -8 initiative -> [0,0].
        # -60*15/24 -> -37; White-perspective tempo -10; -47*3/4 -> -35;
        # clock 99% -> -34 (toward zero, not floor).
        self.assertEqual(int(sp.scores(d,exact=True)[0]),-34)
        self.assertRaises(ValueError,sp.scores,d+.2,True)

    def test_joins_fail_closed(self):
        m,t = make(1)
        b = train.Builder(SCHEMA)
        with self.assertRaisesRegex(ValueError,"FEN mismatch"): b.add(dict(m,fen="other"),t)
        with self.assertRaisesRegex(ValueError,"native baseline mismatch"):
            build([(m,dict(t,white_cp=3001))])

    def test_bootstrap_clusters_and_insufficient_data(self):
        sp = build([make(i) for i in range(8)])
        d = np.array([-.3+i*.07 for i in range(8)])
        a = train.interval(sp,d,{"storm_selfplay":1},200,13)
        self.assertEqual(a,train.interval(sp,d,{"storm_selfplay":1},200,13))
        self.assertLess(a[0],np.mean(d)); self.assertGreater(a[1],np.mean(d))
        sp = build([make(i,group="shared") for i in range(11)])
        self.assertIsNone(train.interval(sp,np.ones(11),{"storm_selfplay":1},200,13))

    def test_blind_test_permutation_and_constraints_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            ds, tr, schema, out = [p/n for n in ["data","traces","schema","out"]]
            schema.write_text(json.dumps(SCHEMA))
            def run(test_score, validation_score):
                rows = [make(i,src,split,outcome=score,totals=[0,0,10,0],stage=0,time_scale=100)
                        for split,score in [("train",1),("validation",validation_score),("test",test_score)]
                        for src in train.SOURCES for i in range(3)]
                ds.write_text("".join(json.dumps(m)+"\n" for m,t in rows))
                tr.write_text("".join(json.dumps(t)+"\n" for m,t in rows))
                cmd = [sys.executable,"-B",str(Path(train.__file__)),"--dataset",str(ds),"--schema",str(schema),
                       "--traces",str(tr),"--out-dir",str(out),"--epochs","25","--rate","1.5","--max-delta","8",
                       "--bootstrap","0","--diagnostic-last-epoch"]
                subprocess.run(cmd,check=True,stdout=subprocess.DEVNULL)
                return json.loads((out/"report.json").read_text()), json.loads((out/"weights.json").read_text())
            a, aw = run(1,1); b, bw = run(0,1)
            self.assertEqual(aw,bw)
            self.assertEqual((a["chosen_epoch"],a["k"],a["history"]), (b["chosen_epoch"],b["k"],b["history"]))
            self.assertNotEqual(a["splits"]["test"]["mix"]["rounded_exact_brier"], b["splits"]["test"]["mix"]["rounded_exact_brier"])
            self.assertGreater(a["changed_integer_weights"],0)
            self.assertLessEqual(max(abs(np.array(aw["rounded"])-[1,-4,6,7])),8)
            self.assertIn("namespace Storm::TexelCandidate", (out/"candidate.h").read_text())
            baseline,_ = run(.5,0)
            self.assertEqual(baseline["chosen_epoch"],0)
            self.assertEqual(baseline["changed_integer_weights"],0)
            diagnostic = json.loads((out/"diagnostic_last_epoch.json").read_text())
            self.assertEqual(diagnostic["epoch"],25)
            self.assertEqual(diagnostic["validation_selected_epoch"],0)
            self.assertNotIn("test", diagnostic)
            self.assertGreater(diagnostic["changed_integer_weights"],0)
            self.assertGreater(diagnostic["validation"]["mix"]["rounded_minus_baseline_brier"],0)
            self.assertFalse(diagnostic["same_integer_weights_as_selected"])
            self.assertNotEqual((out/"diagnostic_last_epoch.h").read_text(),(out/"candidate.h").read_text())


if __name__ == "__main__":
    unittest.main()
