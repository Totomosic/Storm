"""The filtered Fishtest file can propose a record, never validate its outcome."""
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import chess.pgn
from data import extract, RecordBuilder, Rejected
from strong_sources import file_hash, fetch, inspect, raw_records, urls


def item(result="0-1", reason="Black mates", termination=None):
    h=f'[Event "unit"]\n[Result "{result}"]\n[TimeControl "60+0.6"]\n'
    if termination is not None:
        h+=f'[Termination "{termination}"]\n'
    return h+f'\n1. f3 {{-0.85/22 0.1s}} e5 2. g4 Qh4# {{-9.0/10 0.1s, {reason}}} {result}\n\n'


class Sources(unittest.TestCase):
    def test_never_use_cp_label(self):
        good, reason,tc=inspect(item())
        self.assertEqual((reason,tc),("Black mates","60+0.6"))
        self.assertNotIn("-0.85",good)
        self.assertEqual(extract(chess.pgn.read_game(StringIO(good),Visitor=RecordBuilder),
                                 "strong_engine",0,4,1,12).label,0.)
        fake,_,_=inspect(item().replace("2. g4 Qh4#", "2. g4 Nc6"))
        with self.assertRaises(Rejected):
            extract(chess.pgn.read_game(StringIO(fake),Visitor=RecordBuilder),
                    "strong_engine",0,4,1,12)

    def test_candidacy_whitelist_both_tags_and_end_comment(self):
        for bad in [item(termination="adjudication"),item(termination="time forfeit"),
                    item(termination="unterminated"),item(reason="Black wins by adjudication"),
                    item(result="1-0"),item(reason="Black wins on time"),
                    item().replace("0-1\n\n","1/2-1/2\n\n")]:
            with self.subTest(bad=bad):
                self.assertIsNone(inspect(bad)[0])
        s=item();self.assertEqual(list(raw_records(StringIO(s+s))),[s,s])
        with self.assertRaises(ValueError):list(raw_records(StringIO(s),max_game=32))

    def test_preserves_played_book_boundary(self):
        source=item().replace("f3 {-0.85/22 0.1s} e5", "f3 {book} e5 {book}")
        self.assertIn('[BookPly "2"]',inspect(source)[0])
        nonprefix=item().replace("e5 2", "e5 {book} 2")
        self.assertIsNone(inspect(nonprefix)[0])

    def test_pins_and_cache_fail_closed(self):
        r=dict(id="a"*24,revision="b"*40,archive_path="26-01-01/"+("a"*24)+"/"+("a"*24)+".pgn.gz",
               metadata_sha256="c"*64,archive_sha256="d"*64)
        self.assertTrue(urls(r)[0].startswith("https://huggingface.co/datasets/official-stockfish/"))
        for k,bad in [("revision","main"),("archive_path","../outside"),("archive_sha256","")]:
            with self.assertRaises(ValueError):urls({**r,k:bad})
        with TemporaryDirectory() as d:
            p=Path(d)/"source";p.write_bytes(b"content")
            fetch("not accessed",p,file_hash(p),7)
            with self.assertRaises(ValueError):fetch("not accessed",p,"f"*64,7)


if __name__=="__main__":
    unittest.main()
