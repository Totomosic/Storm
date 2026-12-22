"""Disk builder regression tests; no training data is synthesized by the CLI."""
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import chess
import chess.pgn
import data
import large_corpus as lc


def completed_draw():
    b = chess.Board()
    for san in ("e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3 Nb8 "
                "d4 Nbd7 Nbd2 Bb7 Bc2 Re8 Nf1 Bf8 Ng3 g6").split():
        b.push_san(san)
    for _ in range(2):
        for san in ("Nf1", "Bg7", "Ng3", "Bf8"):
            b.push_san(san)
    assert b.is_repetition(3)
    g = chess.pgn.Game.from_board(b)
    g.headers["Result"] = "1/2-1/2"
    g.headers["Termination"] = "threefold"
    return str(g)+"\n\n"


class LargeCorpus(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.db = lc.connect(self.d/"db",1,4,12)
        self.addCleanup(self.db.close)
        self.pgn, self.manifest = self.d/"games.pgn", self.d/"manifest.json"
        self.pgn.write_text(completed_draw()*2+
            '[Result "1/2-1/2"]\n[Termination "ply_cap"]\n\n1. e4 e5 1/2-1/2\n\n')
        self.pin()

    def pin(self):
        self.manifest.write_text(json.dumps({"inputs":[{"path":self.pgn.name,
            "source":"storm_selfplay","sha256":data.file_sha(self.pgn),"provenance":"synthetic test only"}]}))

    def test_checkpoint_and_v1_exact_publication(self):
        # A crash after a committed first game retains its offset, but incomplete
        # chunks cannot be exposed for training. Resume the rest exactly once.
        real = lc.replay
        times = 0
        def crash(game,opts):
            nonlocal times
            times += 1
            if times == 2:
                raise RuntimeError("simulated interruption")
            return real(game,opts)
        with patch.object(lc,"replay",crash), self.assertRaisesRegex(RuntimeError,"simulated"):
            lc.import_manifest(self.db,self.manifest,batch_size=1)
        with self.assertRaisesRegex(ValueError,"incomplete"):
            lc.publish(self.db,self.d/"out",no_prior=True)
        lc.import_manifest(self.db,self.manifest,batch_size=1)
        lc.import_manifest(self.db,self.manifest,batch_size=1)
        baseline = data.build(self.manifest,self.d/"old")
        s = lc.publish(self.db,self.d/"out",target=1000000,no_prior=True)
        self.assertGreater(s["unique_rows"],0)
        self.assertEqual(s["dataset_sha256"],baseline["dataset_sha256"])
        self.assertEqual(s["stats"],baseline["stats"])
        self.assertEqual(s["rejections_and_counts"],baseline["rejections_and_counts"])
        self.assertFalse(s["target_met"])
        self.assertEqual(s["unique_rows"],s["unique_eligible_before_cap"])
        previous = (self.d/"out").resolve()
        lc.exclude(self.db,self.d/"old")
        (self.d/"nested").mkdir()
        s2 = lc.publish(self.db,self.d/"nested"/".."/"out")
        self.assertTrue((self.d/"out").is_symlink())
        self.assertNotEqual((self.d/"out").resolve(),previous)
        self.assertTrue((previous/"dataset.jsonl").exists())
        self.assertEqual(s2["unique_rows"],0)
        self.assertEqual(s2["excluded_opening_groups"],1)
        self.assertEqual(s2["exact_prior_position_overlaps_removed"],baseline["unique_rows"])

    def test_parallel_from_chunk_offsets_bom_crlf(self):
        self.pgn.write_bytes(b"\xef\xbb\xbf"+self.pgn.read_text().replace("\n","\r\n").encode())
        self.pin()
        cmd = [sys.executable,"-B",str(Path(lc.__file__)),"--db",str(self.d/"db"),"--manifest",
               str(self.manifest),"--out",str(self.d/"out"),"--workers","2","--no-prior-corpus"]
        subprocess.run(cmd,check=True,capture_output=True)
        got = json.loads((self.d/"out"/"summary.json").read_text())
        self.assertEqual(got["dataset_sha256"],data.build(self.manifest,self.d/"old")["dataset_sha256"])

    def test_input_and_prior_guards(self):
        lc.import_manifest(self.db,self.manifest)
        with self.assertRaisesRegex(ValueError,"supply --exclude"):
            lc.publish(self.db,self.d/"missing")
        self.pgn.write_text(self.pgn.read_text()+"\n")
        with self.assertRaisesRegex(ValueError,"digest mismatch"):
            lc.import_manifest(self.db,self.manifest)
        with self.assertRaisesRegex(ValueError,"settings"):
            lc.connect(self.d/"db",3,4,12)

    def test_mirror_aliases_transitive_exclusion_and_duplicate_conflicts(self):
        # Direct storage fixture isolates alias graph logic; data.py separately
        # verifies legal labels/quiet sampling on every real ingestion path.
        gens = data.SOURCES
        b = chess.Board()
        fens = []
        for m in ("Nf3","Nf6","e3","e6","d4","d5","Be2","Be7"):
            b.push_san(m); fens.append(b.fen())
        def put(gid,src,keys,fen,setup="",path=(),y=.5):
            p = data.position_key(chess.Board(fen))
            lc.add_game(self.db,(gid,src,y,0,set(keys),setup,path,[(p,fen)]),1,Counter(),src)
        with self.db:
            self.db.execute("INSERT INTO inputs(sha,source,book,info,complete) VALUES (?,?,?,?,1)",
                            ("test",gens[0],0,"{}"))
            put("1",gens[0],["a"],fens[0],path=("bridge",))
            put("2",gens[1],["bridge"],fens[1],setup="bridge")
            put("3",gens[0],["x"],chess.Board(fens[0]).mirror().fen())
            for i,fen in enumerate(fens[2:],4):
                put(str(i),gens[i%2],["clean"+str(i)],fen)
            self.db.execute("INSERT INTO excluded_open VALUES ('bridge')")
        put("1",gens[1],["a"],fens[0])
        put("1",gens[0],["a"],fens[0])
        self.assertEqual(self.db.execute("SELECT count(*) FROM ambiguous_games").fetchone()[0],1)
        self.assertEqual(self.db.execute("SELECT DISTINCT source FROM ambiguous_records ORDER BY source").fetchall(),sorted((x,) for x in gens))
        self.db.commit()
        with self.assertRaisesRegex(ValueError,"conflicting source or result"):
            put("1",gens[0],["a"],fens[2],y=0.)
        s = lc.publish(self.db,self.d/"out",target=4,strong_share=.5,no_prior=True)
        self.assertEqual((s["unique_eligible_before_cap"],s["unique_rows"]),(6,4))
        self.assertEqual(s["excluded_opening_groups"],1)
        rows = [json.loads(line) for line in (self.d/"out"/"dataset.jsonl").read_text().splitlines()]
        self.assertEqual(Counter(r["source"] for r in rows),{gens[0]:2,gens[1]:2})
        self.assertFalse({r["game_id"] for r in rows}&{"1","2","3"})
        # Prior-exposed mirror removed even for an otherwise clean game.
        self.assertEqual(lc.status(self.db)["quarantined_position_keys"],1)

    def test_unblocked_mixed_replay_is_never_selected(self):
        src1,src2=data.SOURCES
        b=chess.Board();b.push_uci("e2e4");fen=b.fen()
        paired=(data.position_key(b),fen)
        for idx,order in enumerate(((src1,src2),(src2,src1))):
            db=lc.connect(self.d/f"order{idx}",1,4,12);self.addCleanup(db.close)
            with db:
                db.execute("INSERT INTO inputs(sha,source,book,info,complete) VALUES (?,?,?,?,1)",("test",src1,0,"{}"))
                for source in (*order,*reversed(order)):
                    lc.add_game(db,("twice",source,.5,4,{"open"},"",[],[paired]),1,Counter(),source,"file-"+source)
                lc.add_game(db,("other",src1,1.,4,{"open"},"",[],[paired]),1,Counter(),src1)
            s=lc.publish(db,self.d/f"snap{idx}",no_prior=True)
            self.assertEqual(s["unique_rows"],0)
            self.assertEqual(lc.status(db)["quarantined_mixed_source_games"],1)
            self.assertEqual(lc.status(db)["quarantined_position_keys"],1)
            self.assertEqual(lc.status(db)["verified_distinct_games"],{src1:1})

    def test_match_root_and_family_replayed_not_trusted(self):
        moves = ["e2e4","e7e5","g1f3","b8c6","f1c4","g8f6"]
        b = chess.Board()
        for m in moves[:4]:
            b.push_uci(m)
        prefix = data.position_key(b)
        for m in moves[4:]:
            b.push_uci(m)
        root = data.position_key(b)
        plan = self.d/"plan.json"
        def spec(prefix):
            return json.dumps({"openings":[{"moves":moves,"opening_group":prefix}]})
        plan.write_text(spec("wrong"))
        with self.assertRaisesRegex(ValueError,"disagrees"): lc.exclude_match(self.db,plan)
        plan.write_text(spec(prefix))
        lc.exclude_match(self.db,plan)
        for t in ["excluded_open","excluded_pos"]:
            self.assertEqual({k for k, in self.db.execute("SELECT k FROM "+t)}, {prefix,root})
        self.assertEqual(self.db.execute("SELECT count(*) FROM prior_match").fetchone()[0],1)

    def test_cross_split_global_mirror_drop(self):
        b = chess.Board()
        pos = data.position_key(b)
        with self.db:
            self.db.execute("INSERT INTO inputs(sha,source,book,info,complete) VALUES (?,?,?,?,1)",("t","s",0,"{}"))
            r = [data.Record(str(i),data.SOURCES[i%2],.5,{str(i)},[]) for i in range(16)]
            self.assertGreater(len({sp for _,sp in data.assign(r,1).values()}),1)
            for i,rec in enumerate(r):
                fen = (b if i%2 else b.mirror()).fen()
                lc.add_game(self.db,(rec.game_id,rec.source,.5,0,rec.keys,"",[],[(pos,fen)]),1,Counter(),rec.source)
        s = lc.publish(self.db,self.d/"out",no_prior=True)
        self.assertEqual((s["cross_split_fens_removed"],s["unique_rows"]),(1,0))


if __name__=="__main__":
    unittest.main()
