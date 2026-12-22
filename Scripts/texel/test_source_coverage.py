from io import StringIO
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import chess
import chess.pgn

import source_coverage as sc


class CoverageTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.d=Path(tmp.name)
        self.db=sc.connect(self.d/"cache");self.addCleanup(self.db.close)

    def test_digest_is_extract_compatible_for_epd_and_variation(self):
        pg='[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/4P3/4K3 b - - 3 16"]\n\n16... Kf7 (16... Kd7) 17. Kf2 *\n'
        game=chess.pgn.read_game(StringIO(pg))
        expected=hashlib.sha256(json.dumps([game.board().epd(),[m.uci() for m in game.mainline_moves()]],separators=(',',':')).encode()).hexdigest()
        self.assertEqual(expected,chess.pgn.read_game(StringIO(pg),Visitor=sc.GameID))

    def test_cached_chunk_and_wrong_checksum(self):
        pg=self.d/"x.pgn";pg.write_text('[Event "local"]\n\n1. e4 e5 *\n')
        manifest=self.d/"input.json"
        item=dict(path=pg.name,sha256=sc.sha(pg),source="storm_selfplay",book_sha256='b'*64,
                  generation_plan_sha256='c'*64,engine_sha256=['d'*64],provenance='fixture')
        manifest.write_text(json.dumps(dict(inputs=[item])))
        self.assertEqual(sc.index(self.db,[],[manifest],{},None)["new_raw_games"],1)
        self.assertEqual(sc.index(self.db,[],[manifest],{},None)["cached_chunks"],1)
        item['sha256']='e'*64;manifest.write_text(json.dumps(dict(inputs=[item])))
        with self.assertRaisesRegex(ValueError,"chunk bytes"):sc.index(self.db,[],[manifest],{},None)

    def test_report_conserves_ambiguous_games_and_fails_on_missing_strong(self):
        ds=self.d/"ds.jsonl"; audit=self.d/"audit.json"
        def row(gid,reg,y):return dict(game_id=gid,source='strong_engine',split='train',opening_group=reg,outcome=y)
        records=[row('g1','a',1)]*2+[row('g2','b',.5)]+[row('g3','b',0)]*3
        ds.write_text(''.join(json.dumps(r)+'\n' for r in records))
        audit.write_text(json.dumps(dict(accepted=True,dataset_sha256=sc.sha(ds),rows=6,games=3)))
        for r in [('g1','A','book1'),('g2','A','book1'),('g2','B','book1')]:
            self.db.execute("INSERT INTO origin VALUES(?,'strong_engine',?,?)",r)
        with self.assertRaisesRegex(ValueError,'unmapped approved-source'):sc.report(self.db,ds,audit)
        self.db.execute("INSERT INTO origin VALUES('g3','strong_engine','B','book2')")
        got=sc.report(self.db,ds,audit)
        mixed=got['by_run']['strong_engine']['(multiple runs)']['train']
        self.assertEqual((mixed['games'],mixed['rows']),(1,1))
        p=got['by_book']['strong_engine']['book1']['train']
        self.assertEqual((p['games'],p['rows'],p['opening_groups']),(2,3,2))
        self.assertEqual(p['white_wdl_rows'],{'white_win':2,'draw':1})
        self.assertEqual(p['effective_groups_by_game_mass'],2)
        ds.write_text(ds.read_text()+'\n')
        with self.assertRaises(ValueError):sc.report(self.db,ds,audit)

    def test_cross_source_quarantine_and_historical_snapshot(self):
        ds=self.d/"ds"; audit=self.d/"audit"
        for src in ("storm_selfplay","strong_engine"):
            self.db.execute("INSERT INTO origin VALUES('same',?,?,?)",(src,"run-"+src,"book"))
        self.db.execute("INSERT INTO origin VALUES('other','strong_engine','A','book')")
        def write(gid):
            ds.write_text(json.dumps(dict(game_id=gid,source="strong_engine",opening_group="F",split="test",outcome=.5))+"\n")
            audit.write_text(json.dumps(dict(accepted=True,dataset_sha256=sc.sha(ds),rows=1,games=1)))
        write('same')
        old=sc.report(self.db,ds,audit)
        self.assertEqual(old['cross_source_content']['published_ids'],1)
        self.assertEqual(old['by_run']['strong_engine']['(cross-source: ineligible)']['test']['rows'],1)
        with self.assertRaisesRegex(ValueError,'quarantined cross-source'):
            sc.report(self.db,ds,audit,strict_cross_source=True)
        write('other')
        final=sc.report(self.db,ds,audit,strict_cross_source=True)
        self.assertEqual(final['cross_source_content'],dict(raw_ids=1,published_ids=0,published_rows=0,strict_final_guard=True))

    def test_metadata_must_agree_with_lock(self):
        with self.assertRaisesRegex(ValueError,'approved strong-engine source'):
            sc.source_tags({'source':'strong_engine','test_id':'fake'},{},self.d,{},False)


if __name__=="__main__":unittest.main()
