import json
from pathlib import Path
import tempfile
import unittest
import chess
from compare_snapshots import compare

class Membership(unittest.TestCase):
    def test_bridge_changes_membership_but_case_does_not_measure_outcomes(self):
        b=chess.Board(); b.push_uci('e2e4'); p=b.fen(); mirror=b.mirror().fen()
        b.push_uci('c7c5'); q=b.fen(); b.push_uci('g1f3'); r=b.fen()
        def row(fen,s,g,f):return json.dumps(dict(fen=fen,split=s,game_id=g,opening_group=f))
        with tempfile.TemporaryDirectory() as d:
            a,n=Path(d)/'a',Path(d)/'n'
            a.write_text(row(p,'train','g1','old-id')+'\n'+row(q,'test','dropped','x')+'\n')
            n.write_text(row(mirror,'test','g1','merged-id')+'\n'+row(r,'validation','new','v')+'\n')
            out=compare(a,n)
            for t in (out['contributing_games'],out['normalized_positions']):
                self.assertEqual((t['common'],t['changed_split'],t['added'],t['removed']),(1,1,1,1))
                self.assertEqual(t['split_transitions']['train']['test'],1)
                self.assertEqual(t['changed_opening_group_id'],1)
            bad=Path(d)/'audit';bad.write_text('{}')
            with self.assertRaisesRegex(ValueError,'accepted audit'):compare(a,n,bad)
if __name__=='__main__':unittest.main()
