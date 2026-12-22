import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import chess

import audit_corpus as audit


class CorpusAuditTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.d=Path(tmp.name)
        self.f=self.d/"dataset.jsonl"
        self.samples=[]
        # Distinct asymmetric quiet non-terminal positions from legal play.
        for ix,line in enumerate(["g1f3","b1c3","d2d3","e2e4","c2c4","g2g3"]):
            b=chess.Board(); b.push_uci(line)
            self.samples.append(dict(fen=b.fen(),source=audit.SOURCES[ix%2],split=audit.SPLITS[ix//2],
                outcome=(0,.5,1)[ix%3],opening_group=str(ix),game_id=str(ix)))
    def save(self,arr=None):
        self.f.write_text("".join(json.dumps(row)+"\n" for row in (self.samples if arr is None else arr)))
    def test_counts_shares_and_digest(self):
        self.save()
        out=audit.audit(self.f,require_mixed=True,expected_rows=6)
        self.assertEqual(out["games"],6)
        self.assertEqual(out["opening_groups"],6)
        rep=out["by_split"]["validation"]["strong_engine"]
        self.assertEqual(rep["white_outcome_counts"],{"0.0":{"rows":1,"games":1}})
        self.assertEqual(rep["effective_groups_by_game_mass"],1)
        self.assertEqual(out["dataset_sha256"],hashlib.sha256(self.f.read_bytes()).hexdigest())
        with self.assertRaisesRegex(ValueError,"expected 7 rows"):audit.audit(self.f,expected_rows=7)
    def test_target_and_source_floor(self):
        self.save(self.samples[:-1])
        with self.assertRaisesRegex(ValueError,"required floor"):audit.audit(self.f,min_source_share=.45)
        with self.assertRaisesRegex(ValueError,"at least 6"):audit.audit(self.f,min_rows=6)

    def test_mirror_and_clock_cannot_disguise_duplicate(self):
        b=chess.Board(self.samples[0]["fen"]).mirror(); b.halfmove_clock=41
        self.save(self.samples+[dict(self.samples[2],fen=b.fen())])
        with self.assertRaisesRegex(ValueError,"duplicate normalized"):audit.audit(self.f)
    def test_opening_or_game_across_splits(self):
        for key,pattern in [("game_id","inside a game"),("opening_group","different splits")]:
            rows=[dict(m) for m in self.samples];rows[-1][key]=rows[0][key]
            self.save(rows)
            with self.assertRaisesRegex(ValueError,pattern):audit.audit(self.f)
    def test_prior_position_id_and_alias(self):
        prev=self.d/"prior";prev.mkdir()
        p=prev/"dataset.jsonl";p.write_text(json.dumps(self.samples[0])+"\n")
        (prev/"summary.json").write_text(json.dumps(dict(unique_rows=1,dataset_sha256=hashlib.sha256(p.read_bytes()).hexdigest())))
        keys=prev/"opening-keys.json";keys.write_text('["opening-key"]')
        self.save()
        with self.assertRaisesRegex(ValueError,"mirror overlaps"):audit.audit(self.f,excludes=[prev])
        with self.assertRaisesRegex(ValueError,"opening alias overlaps"):audit.audit(self.f,excludes=[prev],opening_keys=keys)
        p.write_text(p.read_text()+"\n")
        with self.assertRaises(ValueError):audit.audit(self.f,excludes=[prev])
    def test_match_plan_replay_and_quiet_filter(self):
        b=chess.Board();b.push_uci("g1f3")
        op={"moves":["g1f3"],"opening_group":audit.identity(b)}
        plan=self.d/"plan.json";plan.write_text(json.dumps({"family_plies":1,"openings":[op]}))
        self.save()
        with self.assertRaisesRegex(ValueError,"mirror overlaps"):audit.audit(self.f,match_plans=[plan])
        op["opening_group"]="wrong";plan.write_text(json.dumps({"family_plies":1,"openings":[op]}))
        with self.assertRaisesRegex(ValueError,"does not match replay"):audit.audit(self.f,match_plans=[plan])
        b=chess.Board("4k3/8/8/3q4/4P3/8/8/4K3 w - - 0 1")
        self.save([dict(self.samples[0],fen=b.fen())])
        with self.assertRaisesRegex(ValueError,"not quiet"):audit.audit(self.f)


if __name__=="__main__":
    unittest.main()
