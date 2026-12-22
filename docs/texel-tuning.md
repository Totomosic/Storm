# Tuning Storm from finished games

Can Storm's classical weights predict who scores the point? This offline experiment fits its evaluation to **final White game scores**: win = 1, draw = ½, loss = 0. A stronger engine may play some of the games, but its evaluation is never a label. The output is ordinary integer constants, not a neural network. No part of this pipeline runs during a normal game.

**First pilot: keep the existing weights.** On 2,344 positions from 223 contributing games, validation preferred epoch zero over every rounded candidate. The final training epoch changed 53 of 906 weights. In a separate, colour-swapped match against baseline it scored 7 wins, 9 draws, 8 losses, with no caps. That is not evidence to ship it. [Source games and exclusions](texel-pilot-sources.md) · [Machine-readable pilot result](texel-pilot.json)

## Run an experiment

Use Linux, GNU C++17, Python 3.10+ and a checkout with its pinned spdlog submodule. The pilot used x86-64, GCC 14.2, Python 3.12, chess 1.11.2, NumPy 2.3.5 and SciPy 1.17.0. Operate in a fresh output directory for each experiment. Do not check generated binaries, game archives, weights or environment credentials into the engine repository.

```sh
git submodule update --init Storm-Lib/vendor/spdlog
python3 -m venv .venv
. .venv/bin/activate
pip install chess==1.11.2 numpy scipy
D=Scripts/texel
O=bin/texel/my-first-run
mkdir -p "$O"
python "$D/build.py" --target trace --output "$O/trace"
python "$D/build.py" --target engine --output "$O/baseline"
```

1. Start with permitted completed games for both sources. Create the [input manifest](texel-pilot-sources.md#run-with-your-own-permitted-pgns); record the actual origins and hashes. Colour-swapped games from the same family must remain in the same split. Use `generate.py` to play new external-engine games locally; no third-party service is required.
2. Import the games, audit grouping, then fit. The trainer checks each traced FEN against Storm's static evaluation **before fitting**. The following are the pilot settings:
   
   ```sh
   python "$D/data.py" --manifest sources.json --out "$O/corpus" --seed 1 --per-game 12 --family-plies 4
   python "$D/verify_pipeline.py" --trace "$O/trace" --dataset "$O/corpus/dataset.jsonl"
   OPENBLAS_NUM_THREADS=1 python "$D/train.py" --dataset "$O/corpus/dataset.jsonl" \
       --trace-bin "$O/trace" --out-dir "$O/fit" --epochs 30 --rate .75 --l2 1e-5 \
       --strong-share .5 --max-delta 32 --seed 20261222 --diagnostic-last-epoch
   ```

   The trainer writes `report.json` (calibration, model selection, grouped and source-specific metrics), `weights.json` (named absolute defaults, floating-point and rounded values) and `candidate.h` (the validation-selected integer model). With `--diagnostic-last-epoch`, a **separate** report describes the last training epoch using validation only; a header is emitted if it changes a weight. Neither artifact replaces the selected model. Reserve a held-out test set for final reporting, **not** to choose better data settings after inspecting the result.
3. Build the candidate and run the same executable regression tests as for a release. Only compile a header you generated or trust; it is C++ source, not a data-only interchange format.

   ```sh
   python "$D/build.py" --target engine --weights "$O/fit/candidate.h" --output "$O/candidate"
   python -m unittest discover -s "$D" -p 'test*.py'
   python Storm-Test/uci_regressions.py "$O/baseline"
   python Storm-Test/uci_regressions.py "$O/candidate"
   ```

4. Test playing strength separately. Predeclare a new opening book (JSON of `{"openings":[{"id":"…","moves":["e2e4",…]}]}`; UCI moves from the starting board), both binaries, budget and stopping rule. Exclude **all** corpus roots, families and sampled positions. Supply the same family boundary to both tools. The match alternates engine colours on each selected opening, starts fresh processes, and records PGNs, binary hashes, seed, raw results and engine-reported nodes and elapsed move time. Unfinished games stay unfinished.

   ```sh
   python "$D/paired_match.py" --baseline "$O/baseline" --candidate "$O/candidate" \
       --book match-openings.json --exclude "$O/corpus/opening-keys.json" \
       --exclude-positions "$O/corpus/dataset.jsonl" --family-plies 4 \
       --out-dir "$O/match" --pairs 12 --nodes 4000 --max-plies 240 --hash-mb 16 --seed 192307
   ```

   When epoch zero wins, there is no new selected model to play. In this pilot, for a deliberate end-to-end test, the candidate binary in step 4 was built with `diagnostic_last_epoch.h`. Its game result does **not** override validation or establish an Elo difference.

## What the objective measures

Following Andrew Grant's [*Evaluation & Tuning in Chess Engines*](https://github.com/AndyGrant/Ethereal/blob/master/Tuning.pdf), first collect sparse feature counts and then optimize expected scores without rerunning the engine for every parameter change. For White's static evaluation *s* in centipawns, the prediction is `p = 1/(1+10^(-K s/400))`. This predicts one expected score; it does not predict three independent W/D/L probabilities. Fit *K* on baseline **training** positions only; hold it fixed while optimizing. The loss is mean squared error between *p* and the observed game score, plus L2 on deviations from the current weights. Each source receives its chosen weight (here 50/50); within each source games have equal mass, and within each game its positions have equal mass. This prevents a long draw or a larger archive dominating silently.

Each stage has 384 piece-square entries, 66 mobility buckets and three pawn-structure terms. The four sparse matrices retain separate White/Black and midgame/endgame totals so that per-side initiative isn't treated as a linear difference. Phase interpolation, tempo, static-draw overrides, halfmove scaling and score limits are accounted for. Sparse Adam uses the continuous surrogate; validation and test instead use the integer model with the engine's exact truncation. Original weights are always an eligible candidate, and ties select the earliest epoch. Candidate displacement is bounded. The [trace contract](../Scripts/texel/trace.md) defines coordinates, fixed terms, rounding and how caches are treated. Material values, king-safety tables and other nonlinear features remain unchanged. In an ordinary build the trace and candidate macros are absent.

## What the pilot established

| Metric (lower predictive loss is better) | Current engine | Fixed epoch 30 diagnostic |
| --- | ---: | ---: |
| Mixed validation squared error | 0.062326 | 0.062565 |
| Storm-only validation | 0.070416 | 0.072198 |
| Stockfish-only validation | 0.054237 | 0.052933 |
| Untouched mixed test, validation-selected model | 0.069783 | Not used to judge the diagnostic |

Calibration selected K=1.25. Only **three** opening families reached validation and four reached test. The two source-specific validation losses moved in opposite directions; neither is a reliable estimate of playing strength. In the match, the diagnostic scored **47.92%**, opening-pair bootstrap 95% interval **33.33–60.42%** (12 complete pairs). The original in-game UCI sample suggested 1.985M vs 2.109M NPS (−5.88%), but its final node counts and last completed-depth times were not synchronized. The engines also visited different positions. Treat those numbers as approximate, not a speed regression. The supplied runner now times each move through bestmove.

As a separate speed check, 72 fresh searches ran on the same 12 roots, at 250,000 nodes, 1 thread and 16 MiB hash, in two counterbalanced passes. Diagnostic root-geometric-mean NPS was −8.43% (root bootstrap 95% interval −18.58% to +1.23%); the unchanged-header control was +1.74% (−4.43% to +7.85%) with all 24 search signatures matching baseline. Neither interval excludes zero. To repeat, run `python Scripts/texel/bench.py --plan "$O/match/plan.json" --baseline "$O/baseline" --candidate "$O/candidate" --out "$O/bench.json"`, optionally adding `--control UNCHANGED_HEADER_BINARY --cpu ALLOWED_LINUX_CPU`.

Independent chess geometry recovered the sparse counts on all 2,344 pilot positions; 860/906 weights activated. The production engine compiled with the actual diagnostic header agreed with the exact trainer on every position, changing 1,624 scores (maximum absolute change 24 cp). The selected header changed none. A separate stress test perturbed all 906 weights, and every reconstructed score still matched. Sixteen tooling tests and 39 UCI regressions per production binary passed. These check correctness, not strength.

## Scaling this up

For resumable disk-backed production and independent audits, see [building a large verified corpus](texel-scale.md).

- Freeze distinct training, validation, test and match collections **in advance**. Add much more varied opening play, time controls, results and endgame types, not just more positions per game. Record book and engine provenance, redistribution rights, termination reasons, versions, budgets and whether tablebases or adjudication were used. Keep the two source labels even when they share opening families.
- Inspect effective numbers of games/opening families, not just FEN counts. Check group overlap, duplicate mirrors, validation class coverage, per-weight activation and coverage by phase. Start with a smaller or grouped feature set if the data cannot support hundreds of independent weights. Smoothing or shared priors across adjacent squares/mobility may be worth a separately registered experiment.
- With enough independent openings, pre-register Storm-only, stronger-engine-only and mixed-source fits, using the **same** splits, then compare rounded held-out losses source by source with opening-clustered uncertainty. More balanced, independently generated Storm **current-version** self-play should help establish whether the historical source is representative. Do not use this already-inspected pilot test to choose the next experiment.
- Before proposing a weight change, build on the current engine revision, run correctness and equal-work speed checks at common roots, then use a substantially larger independent paired match (e.g. predeclared 100/500/1000 ms per move in Storm Lab). Use a fixed sample size or a prospectively defined sequential test; matchmaking score and NPS can move in opposite directions. A validation-loss gain alone does not justify a merge.
