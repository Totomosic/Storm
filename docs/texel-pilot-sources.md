# Texel v1: where the labels came from

The target is the **final game result for White**, not the side to move and not a teacher engine's evaluation. The public source tree does not contain user games, opening-book dumps, external engine binaries or the local pilot corpus.

## Pilot

| Source | Inputs | White W/D/L (games) | Train / validation / test (unique positions) |
| --- | --- | ---: | ---: |
| Storm classical self-play | 144 completed local games; 40 capture-replication and 32 release-pair-final openings, each played both colours | 39 / 78 / 27 | 1,219 / 69 / 181 |
| Strong engine | 80 freshly generated Stockfish 19 self-play games on the same 40 capture-replication openings, 2 legs each | 24 / 37 / 19 | 678 / 68 / 129 |

The Storm engines were historical classical test builds, not the tuned candidate. Both sides had 200 ms/move, 1 thread and 32 MiB hash. The two Stockfish seats had unequal fixed node limits (2,000 and 5,000, colour-swapped), 1 thread and 16 MiB hash. A fresh process played both colours in each game; hash entries could be reused **within** that game. No teacher search score, privately recorded game, or human game entered this pilot. Stockfish is an external game producer, not a neural feature, build dependency or runtime component of Storm. Its very short games-at-fixed-nodes are not representative of long-TC elite-engine chess. Both opening sets are 16-ply public-opening samples previously frozen from the local 8moves_v3 PGN; no licensing claim is made about redistributing that book.

**Verified endings:** Storm: 66 checkmates; 15 automatic draws (all insufficient material); 63 claimable draws (61 threefold repetition, 2 fifty-move rule). Stockfish: 43 checkmates; 14 automatic draws (10 insufficient material, 4 stalemates); 23 claimable draws (19 threefold repetition, 4 fifty-move rule). Neither source had a timeout, adjudication, unfinished game or ply cap. Labels were confirmed by replay as described below.

**Historical Storm build identities:** capture-replication used `b64d6a60712de1cdcbf48f1c14b32f14ec1a57b6` (release-capture) vs `273429d14db51a9f1a1bbfdd6b7fbea0cfc2d3dc` (correctness-v2); release-pair-final used `ee5c85151877f8ee2e8bdaeb318543d46ffa32ca` (release-pair build) vs `28816c88eb5b8ad5c6bb616ccee4751871bb8970` (original baseline). Commit IDs are from the archived build records and baseline plan/report. All four local binary SHA-256 values match the corresponding match manifests; the original baseline's digest also matches the one recorded alongside its commit in the plan.

- 224 verified unique games, 223 contributing positions; all 80 Stockfish games terminated legally before the 400-total-ply cap. A completed game can legitimately have no positions that pass the filter.
- 2,355 sampled occurrences, 2,344 unique positions. Across both sources, train = 1,897 positions / 179 contributing games / 26 unique opening groups; validation = 137 / 14 / 3; test = 310 / 30 / 4. Groups shared across sources are counted only once. Zero cross-split sampled-position collisions in this run. Validation has only **three opening groups** (14 contributing games); the strong-engine validation subset has no Black win. Do not treat tiny changes in held-out error as playing strength.
- Classical PGNs: `capture-replication.cpu0.pgn` SHA-256 `095cb3973effab8bb3bf5cea2c89cd46b58744dbd9b6b764b30e9e46e04f6b6c`; `release-pair-final.cpu{0,1,8}.pgn` digests respectively `43c6f763c449a36b4a9d1a3f00c18d42b8e697d7f737a748375be11d40caa2c4`, `2c60db29629d14f51999ec42da55a645b1f0a2c3e9f2cd692c430f6cc3da1cff`, `f495f8950038e9785168276863373a48549b23c295415176fcd1f263c52e4359`.
- Strong-engine binary `0f83d24cc46d2c66c60f16001af5444873bc112b7d028594513426894c12da19`, input openings JSON `a9b60d0e3ca2e5b2bfbb7d2d9cbaa286730dee1027fda7118984abe08ff821a7`, output PGN `c0aea22bd0310c913d194388f11613b4d1cc7ab6a62ddcdc8e044614bf2b1eb8`.
- Final JSONL SHA-256 `4ff970fc311ac91356cd61fe663346f673880f0e7695240572da1095aa6bda65`. The local manifest also records classical engine binary and book hashes. Loss results and any playing-strength gates belong in the tuning report, not this provenance record.

## Run with your own permitted PGNs

Install `chess==1.11.2` into a Python environment. Create a JSON manifest with one entry per PGN. Paths are relative to the manifest. Supply a truthful source classification, provenance and the SHA-256 digest of the exact input bytes (e.g. `sha256sum games.pgn`). Never infer player identity/strength from a result or PGN name alone.

```json
{"inputs":[
  {"path":"storm.pgn","source":"storm_selfplay","sha256":"<64 hex digits>","book_plies":16,"provenance":"Classical Storm builds, revision IDs, engine settings and book"},
  {"path":"strong.pgn","source":"strong_engine","sha256":"<64 hex digits>","book_plies":16,"provenance":"External engine, version, settings and book"}
]}
```

```sh
python Scripts/texel/data.py --manifest sources.json --out corpus --seed 1 --per-game 12 --family-plies 4
python -m unittest discover -s Scripts/texel -p test_data.py
```

For local strong-engine generation, prepare `{"openings":[{"moves":["e2e4","e7e5"]}]}` (use many genuine openings). Use a separately obtained UCI binary and the intended frozen ordered book. The script creates a **new** file and refuses to overwrite an old run:

```sh
python Scripts/texel/generate.py --engine /path/to/stockfish --openings strong-openings.json --roots 40 --workers 3 --nodes 2000 5000 --cap 400 --output stockfish19.pgn
```

## Inclusion, split and de-duplication

1. Replay legal standard chess, including setup FENs; reject invalid positions, reported parser errors, null moves, continuations after an automatic ending, and inconsistent/missing result headers or movetext markers. Accept checkmate and automatic draws only with a matching result. A claimable repetition/fifty-move draw needs a verifiable board/history and an appropriate termination reason; with no reason, an actually reached claim suffices, not a hypothetical next move. Drop timeouts, resignations, caps, adjudications, and unknown reasons rather than encoding them as draws. Source tags are the manifest author's attestation, not independently authenticated. Only the PGN mainline is sampled.
2. Move-order transpositions at either the four-ply family boundary or the recorded book exit, and colour mirrors, share a group. A nonstandard starting FEN is itself an opening identity. FEN-start games are linked to ordinary PGNs that reached the setup position in the book. Counters do not define a new family. Set the actual `book_plies` in the manifest when known; a per-game `BookPly` tag overrides it. Without it, only the four-ply family (or setup FEN) is available. This is a defined structural boundary, not a full ECO taxonomy. Full games are hashed from their start and move list; a duplicate cannot receive two different labels or sources.
3. A seeded hash assigns each **connected opening group** as a whole to train / validation / test with 70% / 15% / 15% probabilities. Fractions are not quotas; small corpora can have empty splits. All legs at the same opening stay together. Freeze input files, seed and generated split **before fitting**. Adding a game that bridges opening groups can change the split; treat a revised corpus as a new experiment, not additional unbiased test evidence.
4. Sample after the book and ply 12, never the final board or a board in check; require two plies since a capture, promotion or check. Exclude legal immediate promotions, captures of more valuable pieces and captures to undefended squares. This inexpensive heuristic is **not** SEE, a quiescence search or a guarantee of tactical quietness. From candidates, take up to 12 in deterministic, outcome-independent hash priority, spaced at least six plies apart.
5. Normalize positions by the first four FEN fields (legal en passant) and their colour mirrors; use the minimum for identity, retain the **original orientation and corresponding White result** for the selected row. Drop positions that would appear in multiple splits. Within one split pick one representative game by a seeded hash, giving each contributing game one chance independent of repeats and result. This preserves a conflicting empirical result mixture **in expectation**, not exactly in a given sample. Longer games can still contribute more eligible positions; examine game/group-balanced losses, source-specific effects and confidence intervals before interpreting a candidate.
6. `corpus/dataset.jsonl` contains `fen`, `outcome`, `source`, `game_id`, `opening_group`, `split`. `summary.json` gives source hashes, counts and exclusions. `opening-keys.json` lists forbidden corpus opening keys for a separate playing-strength book. Do not source the validation match from the tuning train/validation/test openings.

This v1 importer holds the candidate sample and group identities in memory. It targets local pilots; larger archives should be sharded/spooled with *global* group and position reconciliation, not independently split then concatenated.
