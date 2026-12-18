# Storm
C++ UCI Chess engine inspired by [Stockfish](https://stockfishchess.org/).
Created using ideas learned during the development of [Boxfish](https://github.com/Totomosic/Boxfish).

Example of the engine running [here](https://totomosic.github.io). (built to WebAssembly with Emscripten, note there is ~10x speed decrease compared to native code)

Storm uses a built-in classical evaluator. No external network file is needed. When
upgrading from a build that advertised the old `Use NNUE` UCI option, remove that
option from GUI engine profiles; the executable ignores the legacy command.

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

## Testing on Linux:
1. After generating the Makefiles, run `make -j<number_of_cores> Storm-Cli Storm-Test config=dist`.
2. Run `./bin/Dist-linux-x86_64/Storm-Test/Storm-Test` for the library tests.
3. Run `python3 Storm-Test/uci_regressions.py ./bin/Dist-linux-x86_64/Storm-Cli/Storm-Cli` to exercise the UCI executable.

## Building SWIG:
On linux, must use the ```config=distshared``` when building.
1. Install SWIG
2. Setup a ```SwigConfigWindows.lua``` or ```SwigConfigLinux.lua``` depending on your platform. (Copy from ```SwigConfig.example.lua```)
3. Build the ```Storm-Swig``` project as above for your platform

## Building Emscripten
1. Install emsdk
2. Run ```emsdk activate``` then inside ```Storm-Emscripten``` run ```python build.py```
3. Outputs are located in ```bin/Web```
