"""Small immutable-plan and scoring regressions, without a running engine."""
import json
import os
import sys
from unittest.mock import patch
from pathlib import Path
import tempfile
import unittest

from paired_match import position_key, read_openings, summarize, limit_for, play, main
import chess


class PairedMatch(unittest.TestCase):
    def test_caps_are_not_draws(self):
        result = summarize([('one',[{'score':None},{'score':1}]),
                            ('two',[{'score':.5},{'score':0}])],42)
        self.assertEqual((result['wins'],result['draws'],result['losses'],result['caps']), (1,1,1,1))
        self.assertEqual(result['paired_score'],.25)
        self.assertIsNone(result['paired_ci95'])
        self.assertIsNone(result['score_over_all'])
        self.assertEqual(result['score_bounds'],[.375,.625])

    def test_engine_reported_nps(self):
        games=[dict(score=1,nodes=[100,180],engine_ms=[20,30]),dict(score=0,nodes=[50,120],engine_ms=[10,20])]
        self.assertEqual(summarize([('x',games)],1)['game_nps']['baseline'],5000.)
        self.assertAlmostEqual(summarize([('x',games)],1)['game_nps']['percent_change'],20.)
        self.assertIsNone(summarize([('x',[{'score':None}])],1)['game_nps']['percent_change'])

    def test_time_controls_are_exclusive(self):
        self.assertEqual(limit_for(None,100).time,.1)
        self.assertEqual(limit_for(4000,None).nodes,4000)
        for args in ((None,None),(4000,500),(0,None),(None,99)):
            with self.assertRaises(ValueError):limit_for(*args)
        args=["paired_match.py","--baseline","a","--candidate","b","--book","c","--out-dir","x","--nodes","42","--movetime-ms","500"]
        with patch.object(sys,"argv",args), self.assertRaises(SystemExit):main()

    @unittest.skipUnless(os.environ.get("STORM_TEXEL_TEST_ENGINE"),"set STORM_TEXEL_TEST_ENGINE for a real UCI smoke")
    def test_real_timed_pair_stops_at_cap(self):
        exe=Path(os.environ["STORM_TEXEL_TEST_ENGINE"])
        root=dict(id="smoke",moves=["e2e4","e7e5","g1f3","b8c6"])
        pair=[]
        for white in (True,False):
            g,res=play(exe,exe,root,white,plies=1,hash_mb=16,movetime_ms=100)
            self.assertEqual((res["score"],res["termination"],res["post_book_plies"]),(None,"ply_cap",1))
            self.assertEqual(g.headers["MoveTimeMs"],"100")
            self.assertNotIn("NodeLimit",g.headers)
            self.assertGreater(sum(res["engine_ms"]),0)
            pair.append(res)
        summary=summarize([("smoke",pair)],7)
        self.assertEqual((summary["caps"],summary["draws"]),(2,0))
        self.assertIsNone(summary["game_nps"]["baseline"])

    def test_exclude_opening_family_and_root(self):
        r=dict(moves=['e2e4','e7e5','g1f3','b8c6','f1c4'])
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'book';p.write_text(json.dumps({'openings':[r,dict(r)]}))
            self.assertEqual(len(read_openings(p,set())),1)
            b=chess.Board(); b.push_uci(r['moves'][0]); b.push_uci(r['moves'][1])
            self.assertEqual(read_openings(p,{position_key(b)},2),[])
            board=chess.Board()
            for move in r['moves'][:4]:board.push_uci(move)
            self.assertEqual(read_openings(p,{position_key(board)}),[])
            board.push_uci(r['moves'][4])
            self.assertEqual(read_openings(p,{position_key(board)}),[])
            p.write_text(json.dumps([dict(r,fen=chess.STARTING_FEN)]))
            with self.assertRaises(ValueError):read_openings(p,set())

if __name__ == '__main__':unittest.main()
