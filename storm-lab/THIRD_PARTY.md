# Included third-party components

* **python-chess**, Python distribution **chess 1.11.2**, Niklas Fiekas and contributors, GPL-3.0-or-later. The unmodified Python sources are in 'vendor/chess/' and the full license and upstream metadata are in 'vendor/chess-1.11.2.dist-info/'. Upstream: https://github.com/niklasf/python-chess ; source distribution SHA256 a8b43e5678fdb3000695bdaa573117ad683761e5ca38e591c4826eba6d25bb39.
* **spdlog**, Gabi Melman and contributors, MIT (bundled fmt headers carry their own notices). The headers used by the supported Storm revision are in 'deploy/spdlog/include/'. The upstream revision and license are included adjacent to them. Upstream: https://github.com/gabime/spdlog.
* Standard opening positions are move sequences / FEN records from the published 8moves_v3 engine opening book; source digest and selection seed are recorded in 'openings.json'. No private game, account, or player data are included. 'imbalanced.json' contains separately curated public chess opening lines and annotations, and the finite-node reference screen is not a guarantee of equality.

This application builds the separately maintained public Storm repository on the deployment host; no built engine executable, NNUE net, secret, or hosted data is included here.
