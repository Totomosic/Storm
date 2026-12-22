# External strong-engine source: seven official Fishtest runs

The [official Stockfish Fishtest PGN dataset](https://huggingface.co/datasets/official-stockfish/fishtest_pgns) preserves real Stockfish-vs-Stockfish experiments. Its [pinned dataset card](https://huggingface.co/datasets/official-stockfish/fishtest_pgns/blob/9618a7e2ddb3ee76bed713599d59405cb6efd161/README.md) states standard chess, LTC (at least 40 seconds of base time per side), and labels the repository **LGPL-3.0**. “Standard chess” is the variant, not a claim that the external engines used classical evaluation. External NNUE configurations generated games; none of their code, weights, static evaluations, search scores or time annotations are Storm training features or labels. The public Storm branch contains the lock and scripts, not these third-party games or books.

The sole public source lock is [fishtest-sources.json](../Scripts/texel/fixtures/fishtest-sources.json), SHA-256 **fb4b2e35d2b04ce95740b38f267e243c590fa278bc16de345674fbebde243485**. Each entry identifies the immutable dataset revision, source and metadata URLs, compressed byte length, published LFS SHA-256 and metadata SHA-256. These seven archives total **159,043,456 compressed bytes**, not the full archive. Source move times and per-ply comments remain accessible in the original gzips. The normalized PGN preserves the original time-control header, SAN and explicit ending announcement; per-run audits record the histogram of actual machine-scaled time controls.

## Why these runs and which outcomes?

In an exploratory sample of four ordinary adjudicated runs, finishing the game on the board rather than at a score threshold disproportionately left only drawn games. Those runs were **not** used. Of 14,325 runs in the pinned index, 56 had adjudication explicitly disabled. The first two selected tests established feasibility across years and books; four further complete tests broadened the books and test regimes. Finally, a seventh complete 2026 run from the 2024 UHO Lichess book family was locked **before its PGN was fetched**, to broaden time coverage after observing the previous six sources' aggregate imbalance. This last step is a separately labelled source-design change, not an unbiased estimate on those six tests. No individual game was chosen by its score, color or outcome. Source metadata can report different run totals from the archived PGNs: e.g. killed or retried work. Counts below are from **the actual locked archives**.

| Stage and run (test metadata at the linked official run) | Opening book | Raw PGN W/D/B/* | Passed ending screen: W/D/B |
| --- | --- | --- | --- |
| first: [63e0cb28](https://tests.stockfishchess.org/tests/view/63e0cb2873223e7f52ad9c9b) | UHO_XXL_+0.90_+1.19 | 852 / 745 / 4 / 230 | 852 / 745 / 4 |
| first: [664ebd1e](https://tests.stockfishchess.org/tests/view/664ebd1e928b1fb18de4e4b7) | UHO_Lichess_4852_v1 | 1,616 / 2,603 / 969 / 0 | 1,616 / 2,603 / 969 |
| scale-final: [642b5f5c](https://tests.stockfishchess.org/tests/view/642b5f5c77ff3301150d68ca) | UHO_XXL_+0.90_+1.19 | 2,423 / 2,091 / 8 / 31 | 2,423 / 2,091 / 8 |
| scale-final: [6381a2e8](https://tests.stockfishchess.org/tests/view/6381a2e8d2b9c924c4c4afe4) | UHO_XXL_+0.90_+1.19 | 6,588 / 5,633 / 28 / 302 | 6,588 / 5,633 / 28 |
| scale-final: [67f7bd8e](https://tests.stockfishchess.org/tests/view/67f7bd8e31d7cf8afdc46030) | 8moves_v3 | 1,248 / 28,626 / 102 / 0 | 1,248 / 28,626 / 102 |
| scale-final: [64f25204](https://tests.stockfishchess.org/tests/view/64f25204f5b0c54e3f04c0e7) | UHO_4060_v2 | 17,643 / 17,517 / 92 / 512 | 17,633 / 17,517 / 91 |
| diversity: [69f7ac8d](https://tests.stockfishchess.org/tests/view/69f7ac8d3a3c3e525bb2b22e) | UHO_Lichess_4852_v1 | 10,976 / 16,746 / 6,386 / 0 | 10,976 / 16,746 / 6,386 |
| **Total** | **4 book names, not 7 independent books** | **41,346 / 73,961 / 7,589 / 1,075** | **41,336 / 73,961 / 7,588** |

123,971 raw games; 122,885 candidates with announced legal endings. The 1,086 rejected here include 11 with ostensibly decisive result tags. These are **not counts of accepted games or distinct positions**. Only the downstream strict mainline replay, terminal/claim test, deduplication and opening exclusions determine the training data. A two-run, first-100-per-run v1 replay sanity check passed 200/200; it does not certify the remaining games. Do not count caps, forfeits, adjudications or speculative engine evaluations as labels.

The first six runs alone yielded 30,360 / 57,215 / 1,202 candidates. The seventh run lifts Black wins from 1.35% to 6.17% of all candidates. This does **not** balance White and Black: the XXL and 4060 UHO lines are strongly White-favored in these files, and the 8moves file alone is 95.5% draws. The 2024 and 2026 Lichess-book files share a book; distinct dates do not imply disjoint roots. Report fit quality by source and outcome. Do not swap colors or invent games to claim more observed positions.

## Build identities and settings (base → test)

The official per-run JSON is the source of both full Git revisions, configuration and run info. All tests ran one thread. Base and candidate use the same nominal time and hash settings in each row. Seconds + increment are **not** per-move budgets; the original PGNs contain scaled values and move-time annotations.

| Run | Base revision → test revision | Nominal TC, hash | Test metadata |
| --- | --- | --- | --- |
| 63e0cb28 (2023) | `8d3457a9966f8c744ab7f8536be408196ccd8af9` → `ad3e3d03e712015e296f986d2b13e0000bc8bfd2` | 60+0.6, 64 MiB | typoTest simplification; explicit Use NNUE=true |
| 664ebd1e (2024) | `c14b69790a62aad89fcc471cde482923dfe57f1e` → `10f21ee4b73ac0701494ee4d667ee4104a22f3e2` | 60+0.6, 64 MiB | noSE test vs master |
| 642b5f5c (2023) | `6a6e32dfc80488dfdcd6c23e601063b47729e890` → `eb217a30f15a7b089e5fb9b6c1240cb11a08d5e9` | 60+0.6, 64 MiB | classical_piececount test; explicit Use NNUE=true |
| 6381a2e8 (2022) | `f5a31b7e576e2e56825fcfdff75c739ed545e852` → `3c54109720e3dcfb7934aa2ed22535b2b8f5649b` | 60+0.6, 64 MiB | same-bishop endgame change; explicit Use NNUE=true |
| 67f7bd8e (2025) | `d7c04a942950f1fe3f655bf8b608e8ef21c07628` → `276973162293e49a37469abb9202c9e914301bc4` | 120+1.2, 32 MiB | fixStaleMatePR under high hash pressure |
| 64f25204 (2023) | `4c4cb185aaaa0b3175ca35ab6473f17e9ec64055` → `6074c6a33405e67bf05559c64550e2c450964511` | 60+0.6, 64 MiB | root evaluation/search threshold for rook + knight |
| 69f7ac8d (2026) | `1a882efc7fc22b3b16893a406e6060916022fcc4` → `fa1cb9c7d055291a2bad7e428f187287935fe278` | 60+0.6, 64 MiB | fixKRvK, third LTC attempt |

In 8moves PGNs all 29,976 sources start from the orthodox board and the first sixteen plies are annotated `{book}`; the adapter emits `BookPly "16"` rather than losing the boundary when dropping search annotations. For EPD books the PGN normally starts at a setup FEN. Grouping can bind the FEN root to its mirror, observed families and transpositions in the supplied book paths, but **cannot reconstruct an absent move prefix or guarantee ECO-level ancestry independence**. Never pretend differently ordered unknown histories are distinct evidence.

## Recreate the source files (no account, CLI install or engine needed)

From repository root, with Python 3.11+ and network access to the official repository. Use a fresh output root or the identical immutable inputs on resume. Archive-size limits and SHA validation are checked before use. Source chunking is deterministic and preserves record order; `inputs.json` is published only for a complete stage. Each per-run directory also has its immutable input manifest and audit.

```sh
LOCK=Scripts/texel/fixtures/fishtest-sources.json
sha256sum "$LOCK"
python3 Scripts/texel/strong_sources.py --lock "$LOCK" --stage first --cache work/fishtest/cache --out work/fishtest/first --chunk-games 400
python3 Scripts/texel/strong_sources.py --lock "$LOCK" --stage scale-final --cache work/fishtest/cache --out work/fishtest/scale-final --chunk-games 500
python3 Scripts/texel/strong_sources.py --lock "$LOCK" --stage diversity --cache work/fishtest/cache --out work/fishtest/diversity --chunk-games 500
sha256sum work/fishtest/{first,scale-final,diversity}/inputs.json
```

Expected stage manifest SHA-256 values (in that order):
```
6e3a7521a87bdff9ef1ce2d2d841d60a9b3dea14dfd443a60e38a5c1a7aa7731
44424d5a6b20b2daa5c6b55c09c2b7c395d6db4d939379c5b617c7a85b846dc7
8d0254a1ba24c42a40a8a87211753284290d1abc9e1e9ef85fa479708b79af6a
```

Then feed stage manifests to the **same** disk-backed corpus builder with the frozen experiment settings. Do not publish three locally deduplicated JSONLs and concatenate them. Fishtest produces source data, not independent training and validation splits.

### Independently reconstruct the lock itself

The particular seven-run selection and stage membership are experiment design choices, not metadata that the public corpus can infer. Starting only from their **IDs/order/stages**, revision and chunk-size design, this command re-derives every URL/path/size/archive hash/metadata hash and license from the pinned upstream Git objects and LFS pointers, without reading any prewritten digests. Clone with **no checkout**, **no LFS hydration**; never clone and hydrate the full dataset.

```sh
LOCK=Scripts/texel/fixtures/fishtest-sources.json
mkdir -p work/fishtest
GIT_LFS_SKIP_SMUDGE=1 git clone --no-checkout --filter=blob:limit=20k https://huggingface.co/datasets/official-stockfish/fishtest_pgns work/fishtest/metadata-git
python3 Scripts/texel/strong_sources.py --lock "$LOCK" --git-metadata work/fishtest/metadata-git --rebuild-lock work/fishtest/rebuilt-lock.json
cmp "$LOCK" work/fishtest/rebuilt-lock.json
```
