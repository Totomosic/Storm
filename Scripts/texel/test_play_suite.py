import unittest
import chess, chess.pgn
from play_suite import combined, verify_game

class Suite(unittest.TestCase):
    def test_no_caps_as_draws_or_pseudoreplication(self):
        out=combined([[1]*6,[.5]*5+[None]],215)
        self.assertEqual((out['wins'],out['draws'],out['caps'],out['complete_six_game_openings']),(6,5,1,1))
        self.assertEqual(out['score_bounds'],[8.5/12,9.5/12]);self.assertIsNone(out['complete_opening_bootstrap_ci95'])

    def test_validate_terminal_and_caps(self):
        b=chess.Board();g=chess.pgn.Game();n=g
        moves=['e2e4','e7e5','g1f3','b8c6','f1b5']
        for m in moves:
            x=b.parse_uci(m);b.push(x);n=n.add_variation(x)
        g.headers.update(White='candidate',Black='baseline',Result='*',Termination='ply_cap')
        st=dict(candidate_white=True,nodes=[10,20],engine_ms=[1,2],result='*',score=None,termination='ply_cap')
        verify_game(str(g),st,{'moves':moves[:4]},True,1)
        with self.assertRaises(ValueError):verify_game(str(g),dict(st,score=.5),{'moves':moves[:4]},True,1)
        with self.assertRaises(ValueError):verify_game(str(g),st,{'moves':moves[:4]},True,2)
if __name__=='__main__':unittest.main()
