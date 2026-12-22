# Building a large, verified game-result corpus

This workflow scales the pilot without copying its held-out positions.

The unit being counted is **one retained quiet chess position**, not one raw move, one replayed PGN or one orientation of a mirrored board. The pipeline verifies observed game endings, removes duplicated games, reserves whole known opening groups, and reconciles positions globally before publication. It writes the same JSONL format used by the [classical tuner](texel-tuning.md). No model is trained by the collection tools.

**Progressive milestone, not final training evidence:** one mixed checkpoint contained 153,322 unique positions from 10,155 contributing games and 3,776 known opening/root groups. There were 45,320 Storm and 108,002 stronger-engine positions. Train / validation / test had 107,397 / 22,934 / 22,991 positions. A separate implementation verified the complete file, its split and game identities, all normalized FENs and the original pilot/match exclusions (SHA-256 `1001e1fe8f51a572a18a4052421859a4766e5cdab438851ce8f01034fd2686ae`). This is a provisional corpus; later PGNs can connect opening groups, changing eligible rows or split assignment. Never concatenate progressive snapshots.

## Supply immutable source chunks

For external Stockfish games, see [pinned runs, license, source hashes and extraction commands](texel-strong-sources.md). The source adapter discards explicit forfeits and other non-board endings; that preliminary screen **does not** make a game eligible. The general importer below replays every accepted mainline, including the final board or claim. The pinned seven-run archive produced 122,885 provisional candidates; this is a count of games, not eligible positions. The engine in Storm remains classical-only.

For current Storm games, supply your own authorized opening book (PGN ZIP with standard games and move history), built binary and exact engine revision. Use `selfplay.py plan --help` for full controls; this example targets two swapped games at each of 720 distinct roots.

```sh
D=Scripts/texel
python "$D/selfplay.py" plan --out run-001 --engine ./storm --engine-sha "$ENGINE_SHA256" --revision "$REVISION" \
  --book ./openings.pgn.zip --book-sha "$BOOK_SHA256" --member openings.pgn \
  --book-source "$BOOK_SOURCE" --rights "$RIGHTS" \
  --exclude-keys pilot/corpus/opening-keys.json --exclude-dataset pilot/corpus/dataset.jsonl \
  --exclude-match pilot/match/plan.json --roots 720 --seed 552413 \
  --nodes 20000 12000 --per-game 24 --cap 512
python "$D/selfplay.py" run --out run-001 --engine ./storm --workers 2 --max-games 1440
python "$D/selfplay.py" export --out run-001 --pgn run-001/finished.pgn --manifest run-001/inputs.json
```

Choose worker count and optional Linux CPU affinity to leave headroom. Seat budgets are reversed between colours, each engine uses one thread and 16 MiB hash, and results are replayed before a checkpoint is written. A run may be interrupted and resumed with the same plan and binary. The generator never awards draws for the ply cap, never silently changes engine/book hashes, and can export immutable slot ranges with `--start-slot` and `--stop-slot`. When extending the corpus, supply earlier plan files using `--previous-plan` so an identical or mirrored starting root isn't replayed. An open file with a running producer is not a valid input shard.

## Import, freeze, verify

Use Python 3.11+, chess 1.11.2 and SQLite. On Linux the scalable importer has at most two replay workers. The DB is scratch state with one managed writer, not a public API. Maintain space for SQLite/WAL, temporary reconciliation tables and at least two retained snapshots. Source game manifests have the same schema as [v1](texel-pilot-sources.md); many files and a sequence of manifests may be imported.

```sh
D=Scripts/texel
python "$D/large_corpus.py" --db corpus.sqlite --manifest run-001/inputs.json \
  --exclude pilot/corpus --exclude-match pilot/match/plan.json \
  --per-game 24 --seed 1 --family-plies 4 --workers 2 --ingest-only
python "$D/large_corpus.py" --db corpus.sqlite --manifest strong/inputs.json \
  --per-game 24 --seed 1 --family-plies 4 --workers 2 --ingest-only
python "$D/large_corpus.py" --db corpus.sqlite --status

# Intermediate snapshot: all currently eligible rows, no promise of 1M.
python "$D/large_corpus.py" --db corpus.sqlite --per-game 24 --family-plies 4 --seed 1 \
  --publish-only --out snapshot-progress
python "$D/audit_corpus.py" --dataset snapshot-progress/dataset.jsonl \
  --opening-keys snapshot-progress/opening-keys.json --summary snapshot-progress/summary.json \
  --exclude pilot/corpus --exclude-match pilot/match/plan.json --require-mixed --out progress-audit.json

# Example final design: exactly 750k stronger and 250k Storm rows, IF available.
python "$D/large_corpus.py" --db corpus.sqlite --per-game 24 --family-plies 4 --seed 1 \
  --publish-only --target 1000000 --strong-share .75 --out snapshot-final
python "$D/audit_corpus.py" --dataset snapshot-final/dataset.jsonl \
  --opening-keys snapshot-final/opening-keys.json --summary snapshot-final/summary.json \
  --exclude pilot/corpus --exclude-match pilot/match/plan.json --require-mixed \
  --expected-rows 1000000 --min-source-share .25 --out final-audit.json
```

If no previous corpus exists, use `--no-prior-corpus` explicitly. With previous data, do **not** skip the reserve. The same extractor version and sampling config must be used when resuming a DB. Source hashes and per-chunk offsets guard restart; normalized EPD strings, not just hash digests, define position equality. Same/mirrored positions never count twice. Entire prior groups are rejected, and positions that would cross current splits are dropped instead of moved. Final row caps are deterministic, outcome-blind and never backfilled from a source that happens to have more games. Check the source counts and audit before claiming success. A publish smaller than the requested cap is not a verified million.

## What can still go wrong

- **Different resource counts answer different questions.** The smallest complete audit above took ~40 seconds for 153,322 rows on one cloud run. A separate sparse reconstruction of 42,191 train rows activated 1,939,122 nonzero entries, used 16.2 MB of CSR arrays and peaked around 102 MiB process RSS; this is not a measured memory bound or runtime for a million-row fit. The corpus builder and auditor spool to SQLite. The optimizer streams trace input but keeps final sparse matrices in RAM.
- **An unbalanced opening can make one colour win far more often.** Preserve outcome, run and book provenance. The first 800 admitted stronger games contained two Black wins; a larger seven-run supply has a very different distribution. Do not fill missing classes by manufacturing mirrors or counting repeats. Report calibration on genuinely held-out regimes; repeat headline checks on separate, more balanced openings before promoting a candidate.
- **A root is not necessarily an opening family.** PGNs starting from a nonstandard FEN can lack all preceding moves. We link identical or mirrored roots and other known book-path transpositions. Unknown pre-root ancestors cannot be proved disjoint. Known-root counts are not a count of statistically independent games. An additional whole-book or whole-run holdout is recommended. On the audited historical Storm subset, 52 nominal test groups represented only ~18.8 effective groups when weighted by game mass.
- Keep raw archives and generated datasets private unless redistribution rights are independently established. Source metadata and sampling code can be shared without redistributing opening books. Neither a large row count nor this collection API is evidence of better chess.

### Source-regime audit

A game-count or row-count balance across sources can conceal radically different opening biases. The optional SQLite `source_coverage.py` sidecar reconstructs the same game IDs from the original legal move sequences in hash-verified PGNs, joins only by game ID, and summarizes the published rows by run and book. It does not replace source validation or train a model. See `source_coverage.py --help` for import and report options. On the six-figure checkpoint, one strong run's 253 test games were 136 White wins / 116 draws / **1** Black win; the second's 823 were 264 / 414 / **145**. A supplementary whole-regime holdout should be defined prospectively, rather than treating such different books as interchangeable.

### Freeze partitions before comparing models

The group splitter builds *connected components*: a newly seen game can establish that two earlier book-root aliases were the same opening. The component identifier can change, changing the seed-hashed split of **already seen** games. A position seen across the resulting splits is removed, not moved into both. Deterministic sampling therefore does not mean partitions are append-only.

Use this outcome-blind comparison on actual, immutable files from two independent audits:

```sh
python Scripts/texel/compare_snapshots.py \
  --old old/dataset.jsonl --old-audit old-audit.json \
  --new final/dataset.jsonl --new-audit final-audit.json --out membership-changes.json
```

It reports original × new split counts, removed/added normalized positions and contributing games, changed component IDs, and changed representative game IDs after dedup. No labels or predictions enter this comparison. Between the 58,790 and 153,322 position checkpoints, 64 prior positions disappeared, 23 surviving positions changed representative games, and **zero** surviving rows or games changed split. That result is specific to these two checkpoints; compare the final pair too. Never score an interim model on provisional test partitions, then call the final partition an independent holdout.

Before fitting: freeze the final dataset + opening-keys hashes, member assignments, source manifests, extractor/engine hashes, separate match plan and validation-only development config. Pin them outside the fitting output folder. Perform model or hyperparameter selection on train and validation only. Freeze the selected **rounded** weights, logistic slope and source-mix settings before generating a test report. If a previously held-out game/position enters a future training plan, that test is spent: discard bridging training groups, reserve a fresh whole-book cohort, or explicitly mark the comparison exploratory. An auxiliary book holdout must exclude known overlapping opening groups from **both sources** in its training and validation, not merely omit one PGN file.

Use the explicit two-step CLI rather than the pilot's all-in-one reporting command when choosing a model on a larger dataset. Run development on a final frozen corpus, or on a copy with only test outcomes redacted and the original audited dataset SHA passed via `--sealed-dataset-sha256`. Test rows are not sent to the native tracing process during development; they cannot affect calibration, optimization or selection. Do **not** use intermediate corpora in this example.

```sh
D=Scripts/texel
python "$D/train.py" --validation-only --dataset snapshot-final/dataset.jsonl \
  --trace-bin bin/texel/trace --out-dir frozen-fit --strong-share .5 --epochs 30 \
  --rate .75 --l2 1e-5 --max-delta 32 --seed 20261222
sha256sum frozen-fit/model.lock.json
# Save the chosen hash in the experiment record *before* enabling the sealed test.
# Set CHOSEN_LOCK_SHA to that previously recorded literal, not a dynamic recomputation.
python "$D/score_frozen.py" --dataset snapshot-final/dataset.jsonl --trace-bin bin/texel/trace \
  --weights frozen-fit/weights.json --lock frozen-fit/model.lock.json \
  --lock-sha256 "$CHOSEN_LOCK_SHA" --out sealed-test-report.json
```

Only the second command reads test outcomes for predictive scoring; it checks hashes, K, source weights, feature schema, rounded candidate and test roster without refitting. It refuses to overwrite a prior report. A poor final result is a negative result, not an invitation to try a new hyperparameter against the same test set. A future confirmatory test needs a new untouched reserve.

## After training: a prospective three-control match

Choose openings independently of the fitted weights and final test losses. Freeze an ordered pool *before* fitting. A stronger reference engine can supply plausible, roughly even continuations from a seed repertoire; it never supplies outcome labels. The optional `match_book.py freeze --help` recipe pins its reference binary, predeclared reference-node budgets, seed, prior corpus/match plans and comparison with known keys/positions. For studies without this exact reference build, supply a separately prepared auditable pool rather than substituting another binary unseen. Freeze the reference opening coordinates, not just a random seed.

After the final corpus audit, select the first eligible 24 in that frozen order. The selector checks four-ply family and book-exit positions in *both* board orientations against the final JSONL and all known aliases, observed book paths and position records in the SQLite input database. For PGNs beginning at a FEN this cannot recover unknown earlier opening moves. If there aren't enough eligible roots, stop: do not add or swap openings after looking at game results.

```sh
D=Scripts/texel
python "$D/match_book.py" select --pool pool.json --pool-sha "$PREDECLARED_POOL_SHA256" \
  --snapshot snapshot-final --db corpus.sqlite --pairs 24 --output selected.json
python "$D/play_suite.py" --baseline ./untuned-storm --candidate ./candidate-storm \
  --selection selected.json --out-dir match-evidence --cpus 3 4 5 \
  --hash-mb 16 --max-plies 240 --seed 192307
```

Use three distinct, permitted Linux CPU IDs for your host. Each time control runs one sequential series (100, 500 or 1000 ms per move) on its own CPU, with one search thread and both colours played at every opening. Fresh processes and identical hash settings avoid state leaking between games. For 24 roots, the suite produces 48 games per time control, 144 total. It replays each saved PGN and checks the colour assignment, root, UCI budget, terminal reason/claim, move limit and result. Unfinished games from a ply cap do not score half a point. Rerunning the identical command verifies and reuses completed games; changing binaries, roots, controls, CPU map or harness rejects the old run. A stop file can pause between games. Group all six games per opening when summarizing uncertainty across controls; three controls at one opening are not three independent opening draws.

Report per-control scores/caps and paired intervals, even if they conflict. In-game NPS is unavailable for timed searches when the engine doesn't send a complete node count at bestmove. Use the separate same-root, fixed-node timing benchmark (`bench.py`, e.g. 250,000 nodes/root, two counterbalanced passes) rather than dividing a partial node count by move time. Keep the paired game result separate from that throughput measurement. Positive speed or a short match alone does not establish an Elo gain.

### Ambiguous game provenance

Exact game identity uses the normalized starting position and the full UCI move
sequence, not an engine name. Two independent engine pools can play the same
game (for example, a forced short repetition). If both sources replay to the same
verified result, the scalable importer quarantines the game for both pools and
excludes its ambiguous sampled position keys, including mirrors, globally. It
retains the source records and opening links for audit. It does not pick the
first source or count the game twice. An inconsistent result for identical play
still stops ingestion for diagnosis. Final source coverage independently checks
the raw PGN index against released game IDs (`report --strict-cross-source`).
Historical snapshots can instead report overlaps explicitly without re-attribution.
