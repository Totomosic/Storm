"""Measure membership changes between two frozen corpus snapshots, without using outcomes."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile

import chess

SPLITS = ('train', 'validation', 'test')


def canonical(fen):
    board = chess.Board(fen)
    return min(board.epd(), board.mirror().epd())


def index(db, tag, dataset, audit):
    # tag is private, fixed by caller, never a user-supplied SQL identifier.
    db.executescript(f"CREATE TABLE {tag}p(k TEXT PRIMARY KEY,s TEXT NOT NULL,g TEXT NOT NULL,f TEXT NOT NULL) WITHOUT ROWID;"
                     f"CREATE TABLE {tag}g(k TEXT PRIMARY KEY,s TEXT NOT NULL,f TEXT NOT NULL) WITHOUT ROWID;")
    h = hashlib.sha256()
    n = 0
    with db, dataset.open('rb') as source:
        for line in source:
            h.update(line)
            m = json.loads(line)
            s, game, family = m['split'], m['game_id'], m['opening_group']
            if s not in SPLITS or not game or not family:
                raise ValueError('Invalid split/game/group')
            db.execute(f"INSERT INTO {tag}p VALUES (?,?,?,?)", (canonical(m['fen']),s,game,family))
            db.execute(f"INSERT OR IGNORE INTO {tag}g VALUES (?,?,?)", (game,s,family))
            n += 1
    if audit:
        a = json.loads(audit.read_text())
        if a.get('accepted') is not True or a.get('rows') != n or a.get('dataset_sha256') != h.hexdigest():
            raise ValueError('Snapshot does not match the independently accepted audit')
    return {'sha256': h.hexdigest(), 'rows': n}


def cohort(db, kind):
    old, new = 'a'+kind, 'b'+kind
    total = lambda query: db.execute(query).fetchone()[0]
    transitions = {s: {t: 0 for t in SPLITS} for s in SPLITS}
    join = f" FROM {old} a INNER JOIN {new} b USING(k)"
    for a,b,n in db.execute("SELECT a.s,b.s,count(*)"+join+" GROUP BY a.s,b.s"):
        transitions[a][b] = n
    common = sum(sum(r.values()) for r in transitions.values())
    r = dict(old=total(f"SELECT count(*) FROM {old}"),
             new=total(f"SELECT count(*) FROM {new}"), common=common,
             changed_split=sum(transitions[s][t] for s in SPLITS for t in SPLITS if s!=t),
             changed_opening_group_id=total("SELECT count(*)"+join+" WHERE a.f<>b.f"),
             split_transitions=transitions)
    r.update(removed=r['old']-common,added=r['new']-common)
    if kind=='p':
        r['changed_representative_game'] = total("SELECT count(*)"+join+" WHERE a.g<>b.g")
    return r


def compare(old,new,old_audit=None,new_audit=None,scratch=None):
    with tempfile.TemporaryDirectory(dir=scratch) as folder:
        db=sqlite3.connect(str(Path(folder)/'membership.sqlite'))
        try:
            db.execute('PRAGMA temp_store=FILE')
            db.execute('PRAGMA cache_size=-32768')
            a=index(db,'a',old,old_audit); b=index(db,'b',new,new_audit)
            return dict(old_snapshot=a,new_snapshot=b,normalized_positions=cohort(db,'p'),
                        contributing_games=cohort(db,'g'),
                        note='Outcome-blind identity comparison. Added aliases can join components and reassign prior games. No model scores computed.')
        finally:
            db.close()


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for x in ('old','new','old-audit','new-audit','out'):
        p.add_argument('--'+x,type=Path,required=True)
    p.add_argument('--scratch',type=Path,help='parent for temporary SQLite DB')
    a=p.parse_args()
    if a.out.exists():p.error('Choose a fresh report path')
    r=compare(a.old,a.new,a.old_audit,a.new_audit,a.scratch)
    with a.out.open('x') as f:json.dump(r,f,indent=2);f.write('\n')
    print(json.dumps({k:r[k]['changed_split'] for k in ('normalized_positions','contributing_games')}))


if __name__=='__main__':main()
