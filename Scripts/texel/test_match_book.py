import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import chess
import match_book as m


def snap(folder,rows,aliases):
    folder.mkdir()
    (folder/"opening-keys.json").write_text(json.dumps(aliases))
    (folder/"dataset.jsonl").write_text("".join(json.dumps({"fen":f})+"\n" for f in rows))
    (folder/"summary.json").write_text(json.dumps(dict(unique_rows=len(rows),
        dataset_sha256=m.sha(folder/"dataset.jsonl"),opening_keys_sha256=m.sha(folder/"opening-keys.json"),
        manifests=[{"sha256":"fixture"}])))


class MatchBook(unittest.TestCase):
    def test_mirrors_aliases_hash_and_no_overwrite(self):
        row={"moves":"e2e4 e7e5 g1f3 b8c6 f1b5".split()}
        family,root=m.keys(row)
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)/"snapshot";snap(out,[chess.Board(root+" 0 1").mirror().fen()],[family])
            hits,p=m.snapshot(out,{family,root})
            self.assertEqual(hits,{family,root})
            self.assertEqual(p["rows"],1)
            (out/"dataset.jsonl").write_text("")
            with self.assertRaises(ValueError):m.snapshot(out,{family,root})
            f=out/"x";m.immutable(f,{"first":1})
            with self.assertRaises(FileExistsError):m.immutable(f,{"first":2})
            self.assertEqual(json.loads(f.read_text()),{"first":1})

    def test_raw_db_reservations_include_unused_alias_and_sample(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"canonical.db";db=sqlite3.connect(p)
            for tbl in ("aliases","paths","setups","excluded_open","excluded_pos"):
                db.execute(f"create table {tbl}(k text)")
                db.execute(f"insert into {tbl} values(?)",(tbl,))
            db.executescript("create table manifests(sha text);insert into manifests values('fixture');create table obs(pos text);insert into obs values('sample');")
            db.commit();db.close()
            keys={"aliases","paths","setups","excluded_open","excluded_pos","sample","novel"}
            hits,_=m.db_check(p,keys,["fixture"])
            self.assertEqual(hits,keys-{"novel"})
            with self.assertRaises(ValueError):m.db_check(p,keys,["different"])


if __name__=="__main__":unittest.main()
