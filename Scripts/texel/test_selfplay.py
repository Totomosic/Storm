import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import chess
import selfplay as s


class Checkpoints(unittest.TestCase):
    def test_selection_is_reproducible_distinct_and_balanced(self):
        generated=[([str(i)],str(i%3),"r"+str(i)) for i in range(15)]
        generated += [generated[0]]
        def run():
            return s.choose_roots(list(generated),{"1","r6"},6,125)
        self.assertEqual(run(),run())
        self.assertEqual(len({r["root_key"] for r in run()}),6)
        self.assertEqual([r["family"] for r in run()].count("0"),3)
        self.assertNotIn("r6",{r["root_key"] for r in run()})
        with self.assertRaises(ValueError):
            s.choose_roots(list(generated),set(),17,1)

    def test_checkpoints_validate_digest_slot_and_plan(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp); f=folder/"0000001.json"
            r=dict(slot=1,plan_sha256="abc")
            s.atomic(f,dict(record=r,record_sha256=s.digest(s.encoded(r))))
            self.assertEqual(s.recover(folder,"abc",4),{1:r})
            with self.assertRaises(ValueError): s.recover(folder,"xyz",4)
            with self.assertRaises(ValueError): s.recover(folder,"abc",1)
            s.atomic(f,dict(record=r,record_sha256="0"*64))
            with self.assertRaises(ValueError): s.recover(folder,"abc",4)

    def test_caps_never_become_draws_or_exports(self):
        b=chess.Board()
        self.assertEqual(s.terminal(b,8,8),("*","ply_cap"))
        self.assertIsNone(s.terminal(b,7,8))
        for m in ["f2f3","e7e5","g2g4","d8h4"]:b.push_uci(m)
        self.assertEqual(s.terminal(b,8,8),("0-1","checkmate"))
        with TemporaryDirectory() as tmp:
            out=Path(tmp);(out/"games").mkdir()
            s.atomic(out/"plan.json",{"roots":["a","b"]})
            ph=s.file_sha(out/"plan.json")
            for i,result,game,quiet in [(0,"*",1,0),(1,"1-0",2,4),(2,"1-0",2,4),(3,"1/2-1/2",3,0)]:
                r=dict(slot=i,result=result,game_id=game,quiet_before_global_dedup=quiet,
                       pgn=f"record {i}",plan_sha256=ph,termination="fixture")
                s.atomic(out/"games"/f"{i:07}.json",dict(record=r,record_sha256=s.digest(s.encoded(r))))
            pgn=out/"verified.pgn"
            s.export(SimpleNamespace(out=out,pgn=pgn))
            self.assertEqual(pgn.read_text(),"record 1\n\n")
            self.assertEqual(s.snapshot(s.recover(out/"games",ph,4).values())["unique_finished_with_samples"],1)

    def test_export_refuses_partial_shard_by_default(self):
        with TemporaryDirectory() as tmp:
            out=Path(tmp);(out/"games").mkdir()
            plan=dict(roots=[{}],engine_revision="test",nodes=[20,12],book_plies=16,
                      book_sha256="a"*64,engine_sha256="b"*64)
            s.atomic(out/"plan.json",plan)
            ph=s.file_sha(out/"plan.json")
            r=dict(slot=0,result="1-0",game_id="id",quiet_before_global_dedup=8,
                   pgn="fixture",plan_sha256=ph,termination="checkmate")
            s.atomic(out/"games/0000000.json",dict(record=r,record_sha256=s.digest(s.encoded(r))))
            args=SimpleNamespace(out=out,pgn=out/"shard.pgn",manifest=out/"sources.json",
                                 start_slot=0,stop_slot=2,partial=False)
            with self.assertRaises(ValueError):s.export(args)
            self.assertFalse(args.pgn.exists())
            args.stop_slot=1
            s.export(args)
            entry=json.loads(args.manifest.read_text())["inputs"][0]
            self.assertEqual(entry["slot_range"],[0,1])
            self.assertEqual(entry["sha256"],s.file_sha(args.pgn))
            self.assertFalse(entry["partial"])

    def test_hash_pin(self):
        with TemporaryDirectory() as tmp:
            f=Path(tmp)/"engine";f.write_bytes(b"exact")
            s.check_hash(f,s.digest(b"exact"))
            f.write_bytes(b"changed")
            with self.assertRaises(ValueError): s.check_hash(f,s.digest(b"exact"))


if __name__ == "__main__":
    unittest.main()
