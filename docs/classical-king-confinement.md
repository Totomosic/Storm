# Classical king confinement

An advanced enemy pawn can cramp a king even if it is blocked, undefended,
or not passed. Storm scores this only when a rook or bishop also exerts
direct pressure on the king or its adjacent squares. The term does not
require queens and does not modify NNUE or the search.

A pawn on its fifth relative rank or farther must exclusively deny an
otherwise legal king destination. The attack test uses occupancy without
the king on its original square, accounting for opened rays. Occupied
friendly squares and positions with four or more remaining escapes are
not rewarded. Rook and bishop pressure is counted on distinct squares
from the existing occupancy- and pin-aware attack maps.

The penalty caps at 48 raw middlegame and 64 raw endgame centipawns, with
the existing phase taper. This is a positional evaluation feature, not a
mate detector. Its effect on playing strength should be measured against
an unchanged classical build on paired openings.

Run the synthetic tests on Linux:

```sh
bash Scripts/Linux-GenProjects.sh
make -j2 config=dist Storm-Test
bin/Dist-linux-x86_64/Storm-Test/Storm-Test '[Evaluation]'
```

The fixtures cover both colors, queen-on and queen-off positions, a
blocked or pinned rook, an isolated advanced pawn, overlapping attacks,
a ray exposed by king movement, and the penalty cap.
