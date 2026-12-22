# Matched 100 / 500 / 1000 ms assessment

First freeze an opening **pool**, independently of either tested evaluator. Once the exact
final training publication is sealed, select an **ordered match book** once, before the
first match. The three time controls use the same root IDs, move histories, order, color
swaps, engine binaries, and hash size. Within a control, both seats use the same CPU. An independent reference screen helps avoid
obviously lopsided starts; this is not a random sample of all chess openings.

The collector may rotate intermediate snapshots. Both commands temporarily hold
read-only hard links (or local copies across volumes) of the resolved snapshot's actual
dataset, raw aliases and summary. Each verifies the dataset count and SHA-256 while
streaming positions, plus the raw alias digest. Only candidates' root/family keys and their
color-mirrored orientations enter the intersection lookup, not a 1M-entry Python FEN set.
The canonical DB is queried read-only in a single SQLite transaction. Known book aliases,
all recorded opening paths and setup keys, prior exclusion keys, and all sampled observation
keys (even those absent from the final publication) can disqualify an opening. An FEN-only
source still cannot reveal an unrecorded four-ply route to its setup position.

## Reproduce the locked selection

Use the exact predeclared SHA, not one recomputed from an untrusted replacement. For the
initial reserve the pool is named `pool-v1.json` (SHA
`5dcc79b204e209e9e33e16c88c37cbfe38dd393b93f8dd4ac00cd5a15c441f43`). Its proof
records all prior exclusions, reference and source hashes. The development repertoire
and deterministic reference-continuation recipe are in `match_book.py freeze --help`.
This fixture was frozen against 638,271 published distinct rows, the original pilot and
its matched book, and both the 720- and 11,461-root generation plans.

```sh
python3 Scripts/texel/match_book.py select \
  --pool "$POOL_DIR/pool-v1.json" \
  --pool-sha 5dcc79b204e209e9e33e16c88c37cbfe38dd393b93f8dd4ac00cd5a15c441f43 \
  --snapshot "$LOCKED_FINAL" --db "$CORPUS_DB" \
  --pairs 24 --output selected-final-24.json
```

Entries are taken strictly in pool order; fewer than 24 eligible entries, an unexpected
hash, an absent published manifest in the canonical DB, or an existing output fails.
No changing the pool or swapping openings after inspecting match outcomes. Check that the
published digest is the intended **final** dataset. A preview's 24 openings are not the
final book.

## Fixed movetime vs fixed nodes

Use 1 UCI thread and 16 MiB per engine and an otherwise quiet common host. One game at
a time; pin both seats with `--cpu` to the same permitted Linux logical CPU across all
runs (affinity is not exclusive ownership). For each time control, with fresh outputs:

```sh
python3 Scripts/texel/paired_match.py --baseline "$BASE" --candidate "$CAND" \
  --book selected-final-24.json --pairs 24 --frozen-order --seed 192307 \
  --movetime-ms 100 --max-plies 240 --hash-mb 16 --cpu "$CPU" --out-dir matches-100
```

Repeat with 500 and 1000 ms and distinct outputs. Fixed-node mode remains the default
(4,000 nodes if neither flag supplied). An orchestration layer can call
`play(base, cand, root, candidate_white, plies=240, hash_mb=16, movetime_ms=ms, cpu=cpu)`.
Keep both sides fresh each game, persist complete color-swapped pairs, and record
the binary hashes + selected-book digest before playing. `TimeControl "?"` and
`MoveTimeMs` / `UciGoLimit` distinguish fixed milliseconds per move from a game clock.

A cap after 240 post-book plies is unresolved (`*`), not a draw or a loss. Per-control
reports include W/D/L/caps, full-pair score and opening-pair bootstrap interval,
all-game score bounds if capped, and actual per-seat search-request wall times. Storm
does **not** emit its final full node count for movetime searches: timed game NPS is
deliberately withheld. Use the same-root fixed-node benchmark for throughput. A tiny or
inconclusive sample is not evidence of an Elo improvement.
