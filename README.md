# Storm
C++ UCI Chess engine inspired by [Stockfish](https://stockfishchess.org/).
Created using ideas learned during the development of [Boxfish](https://github.com/Totomosic/Boxfish).

Example of the engine running [here](https://totomosic.github.io). (built to WebAssembly with Emscripten, note there is ~10x speed decrease compared to native code)

Storm uses a built-in classical evaluator. No external network file is needed. When
upgrading from a build that advertised the old `Use NNUE` UCI option, remove that
option from GUI engine profiles; the executable ignores the legacy command.

Optional research workflow: [tune classical evaluation weights from game results](docs/texel-tuning.md). Normal builds do not train or load an external model.

## Features
- Bitboards and magic bitboard move generation
- UCI protocol
- Search:
  - Transposition table with Zobrist hashing
  - PVS search
  - Aspiration windows and iterative deepening
  - Razoring
  - Adaptive null move pruning
  - Futility pruning
  - Late move reduction
- Classical evaluation: material, piece activity, pawn structure, king safety and endgame draws
- All perft tests passed
- Pondering
- SEE move ordering

## Installing:
1. Download or clone this repository (use flag `--recurse-submodules` or `--recursive` to include submodules).
2. If on windows run the `Scripts/Win-GenProjects.bat` script to generate the Visual Studio 2019 project and solution files.

## Building on Windows:
1. Run `Scripts/Win-GenProjects.bat` and build the solution using Visual Studio 2019.
2. Build outputs are located in the `bin` directory.

## Building on Linux:
1. Run `Scripts/Linux-GenProjects.sh` to generate the Makefiles.
2. Run `make -j<number_of_cores> Storm-Cli config=dist` to build Storm.
3. Build outputs are located in the `bin` directory.

### Optional native GCC profile-guided CLI (Linux x86-64)

After generating the Linux Makefiles normally, run:

```sh
python3 Scripts/build_pgo.py -j 2
```

This builds a separate `bin/pgo/Storm-Cli`: first an instrumented engine, then eight short classical UCI searches, then the final optimized executable. The fixed-node searches only collect compiler profiles; they are not strength benchmarks. GCC learns branch and function frequencies, not chess evaluation weights. A normal build is quicker and remains the default. The script never overwrites an existing engine; use `--output PATH` for a different destination. Rebuild and retrain after source changes. Python 3.8 or newer, GNU make, a recent GNU C++ compiler with profile support, and the ordinary Storm dependencies are required; no Python packages or downloaded training data are used. This recipe has been tested on native GCC 14.2 on x86-64; it does not change the MSVC, WebAssembly or ARM builds.

## Testing on Linux:
1. After generating the Makefiles, run `make -j<number_of_cores> Storm-Cli Storm-Test config=dist`.
2. Run `./bin/Dist-linux-x86_64/Storm-Test/Storm-Test` for the library tests.
3. Run `python3 Storm-Test/uci_regressions.py ./bin/Dist-linux-x86_64/Storm-Cli/Storm-Cli` to exercise the UCI executable.

### Replaying a game position (optional)

With the Python package `python-chess` available, compare normal move selection
against specific alternatives on the same game history:

```sh
python3 Scripts/replay_pgn.py /path/to/Storm-Cli game.pgn --at 30w --candidate g5 --candidate Rd1
```

`30w` is the position before White's 30th move (`30b` for Black). Supply one
local PGN; custom starting FENs and repetition history are retained. Candidates
use SAN. Every search starts a fresh process with one thread and 32 MiB hash
when supported, using 200 ms per search by default. Use `--movetime MS` to
change this or `--nodes N` for a fixed-work diagnostic. JSON separates the
actual best move from the last exact PV, whose score is from White's viewpoint.
Forced and unrestricted searches explore different trees; a favorable forced
score does not mean Storm selected that move, or establish a strength gain.

## Building SWIG:
On linux, must use the ```config=distshared``` when building.
1. Install SWIG
2. Setup a ```SwigConfigWindows.lua``` or ```SwigConfigLinux.lua``` depending on your platform. (Copy from ```SwigConfig.example.lua```)
3. Build the ```Storm-Swig``` project as above for your platform

## Building Emscripten
1. Install emsdk
2. Run ```emsdk activate``` then inside ```Storm-Emscripten``` run ```python build.py```
3. Outputs are located in ```bin/Web```
