import contextlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import selfplay as s
import selfplay_driver as d


class DriverChecks(unittest.TestCase):
    def test_audit_requires_reserved_prior_and_actual_match(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp); report=root/"mixed-audit.json"
            ref=dict(accepted=True,rows=10,prior_corpora=[{"sha256":"old"}],
                     reserved_match_plans=[{"sha256":"match"}],published_aliases_checked=7,
                     by_split={p:{"storm_selfplay":{"rows":v}} for p,v in [("train",4),("validation",1),("test",1)]})
            s.atomic(report,ref)
            self.assertIsNone(d.read_audit(report,dict(pilot_sha="wrong",match_sha="match")))
            self.assertEqual(d.audited(root,dict(pilot_sha="old",match_sha="match"))[0],6)

    def test_driver_finishes_ranges_and_restart_registers_no_duplicates(self):
        with TemporaryDirectory() as tmp,contextlib.redirect_stdout(io.StringIO()):
            root=Path(tmp).resolve()
            def make(tag,n):
                folder=root/tag; (folder/"games").mkdir(parents=True)
                cfg=dict(engine_revision="fixture",nodes=[20,12],book_plies=16,book_sha256="a"*64,
                         engine_sha256="b"*64,roots=[{} for _ in range(n)])
                s.atomic(folder/"plan.json",cfg); h=s.file_sha(folder/"plan.json")
                for i in range(2*n):
                    r=dict(slot=i,plan_sha256=h,pgn=f"test {tag} {i}",game_id=f"test {tag} {i}",
                           result="1-0",termination="fixture",quiet_before_global_dedup=5)
                    s.atomic(folder/"games"/f"{i:07}.json",dict(record=r,record_sha256=s.digest(s.encoded(r))))
                return folder,h
            initial,h1=make("init",2); ext,h2=make("ext",1)
            first=initial/"first.json";s.export(SimpleNamespace(out=initial,start_slot=0,stop_slot=2,
                                                                  manifest=first,pgn=initial/"first.pgn",partial=False))
            exe=root/"stub";exe.write_bytes(b"not invoked")
            cfg=root/"config.json";s.atomic(cfg,dict(initial="init",extended="ext",engine="stub",engine_sha=s.file_sha(exe),
                        initial_sha=h1,extended_sha=h2,selfplay_sha=s.file_sha(Path(s.__file__)),
                        first_manifest="init/first.json",first_manifest_sha=s.file_sha(first),first_stop=2,
                        pilot_sha="old",match_sha="match",cpus=[0],chunk_games=2,min_free_gib=3,max_spool_gib=2,
                        storm_goal=250000,extended_max_games=2,max_invocation_hours=1))
            d.run(cfg)
            read=lambda name:json.loads((root/name).read_bytes())
            self.assertEqual(read("storm-driver-state.json")["status"],"exhausted_frozen_plan")
            reg=read("storm-registry.json")
            self.assertEqual([r["slot_range"] for r in reg["shards"]],[[0,2],[2,4],[0,2]])
            d.run(cfg);self.assertEqual(read("storm-registry.json"),reg)
            # A controlled stop must not start another engine process.
            (root/"STOP_STORM").touch()
            d.run(cfg)
            self.assertEqual(read("storm-driver-state.json")["reason"],"STOP_STORM")


if __name__=="__main__":unittest.main()
