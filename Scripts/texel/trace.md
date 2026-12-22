# Offline Storm classical evaluation trace (schema v1)

Use GNU C++17 on Linux, with the repository's pinned spdlog submodule present
(`git submodule update --init`). The builder does not fetch anything. A local
copy of the same headers may be supplied with `--spdlog PATH/TO/include`; its
digest must match. From the repository root:

```sh
python3 Scripts/texel/build.py --target trace --output bin/texel/trace
bin/texel/trace --schema > schema.json
bin/texel/trace < positions.fen > trace.jsonl
python3 Scripts/texel/build.py --target engine --output bin/texel/baseline
python3 Scripts/texel/build.py --target engine --output bin/texel/candidate --weights candidate.h
```

Use a separate output filename for each experiment; building replaces that
file only after a successful link. A regular engine (including a candidate)
contains no trace buffers, counters or cache bypass. Tracing requires
`STORM_TEXEL_TRACE`. Baseline builds without a candidate use Storm's original
PSQT constants and centered linear mobility formula.

## Inputs and coordinates

One standard six-field FEN per line, with single spaces. Invalid structure,
missing kings or pawns on a back rank stop the run with a nonzero exit status;
structural validation is not a proof that a position is reachable. The input
FEN is echoed, not normalized. The data preparation step should provide legal
positions and select appropriate training samples. The trace itself neither
searches nor labels a position.

Schema IDs are contiguous. Defaults are the compiled engine's **absolute**
integer values. PSQT names use a **White-relative board coordinate**: White e4
and Black e5 both activate `psqt.<piece>.e4.<stage>`. The instrumented
square and mobility counts are taken at the same points the evaluator adds
those values. Mobility uses the actual post-pin, mobility-area-filtered attack
count, not pseudolegal movement regenerated outside the engine.

There are 453 features per stage: 6 × 64 PSQT entries (including unreachable
pawn back-rank entries), 9 knight / 14 bishop / 15 rook / 28 queen mobility
buckets, and three pawn terms. The isolated and doubled default values are
negative; their coefficients are positive counts. Doubled means excess pawns
on each file, not all pawns on that file. Supported non-passers contribute
their relative rank index (home rank = 0) when supported. Passed-pawn ranks,
blocked/supported passer discounting, king safety, etc. remain at the original
weights. Pawn-cache hits must not erase features: trace builds recompute pawn
structure on every row.

## Exact score contract

Each row records `features = [[id, white_count, black_count], ...]` and the
original per-side totals **before initiative**, `[WMG, WEG, BMG, BEG]`.
Each feature only changes its own stage. To evaluate a candidate on the trace,
start with those totals and add count × (candidate − default) to each side and
stage. For each side's EG total `v`, replace it with
`v + sign(v) * max(initiative, -abs(v))`. Then, using signed integer division
truncated **toward zero** at each division:

```
mg = WMG - BMG
eg = WEG - BEG
white = trunc((mg * (stage_max - stage) + eg * stage) / stage_max)
white += stm * tempo                  # stm = +1 White, -1 Black
white = trunc(white * 3 / 4)
white = trunc(white * time_scale / 100)
white_cp = 0 if forced_draw else clamp(white, -limit, limit)
```

`stage` is the *endgame* numerator. `time_scale` is integer
`100 - clamp(halfmove_clock, 0, 100)`. `forced_draw` records Storm static
evaluation's special draw overrides, not all search/game adjudications. The
returned `white_cp` is the actual native `Evaluate` result converted to White
perspective, not the formula reimplemented by the tracer. In particular,
the initial position scores +7 with White to move. A candidate tracer built
with `--weights candidate.h` reports candidate totals, scores and defaults.

## Candidate ABI

Pass a trusted, locally generated C++ header to `--weights` (no runtime UCI
option, network file, or NNUE). Schema names and IDs identify the layout:

```cpp
#pragma once
namespace Storm::TexelCandidate {
inline constexpr int Weights[] = { /* all 906 absolute integers in schema order */ };
}
```

The layout checks size and conservative integer bounds at compile time. For
arbitrary model changes **outside** this feature set, regenerate traces from an
updated evaluator; the offsets captured here aren't a general chess evaluator.
