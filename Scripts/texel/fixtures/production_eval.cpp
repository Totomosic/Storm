// Independent comparator: uses the actual non-instrumented entry point used by search,
// not the UCI "eval" display, which omits the halfmove-clock scaling.
#include "Evaluation.h"
#include "Attacks.h"
#include "ZobristHash.h"
#include <iostream>

#ifdef STORM_TEXEL_TRACE
#error Build this comparator without trace instrumentation.
#endif

int main()
{
    using namespace Storm;
    InitRays();
    InitAttacks();
    InitZobristHash();
    InitEvaluation();
    for (std::string fen; std::getline(std::cin, fen);)
    {
        const auto p = CreatePositionFromFEN(fen);
        const int score = Evaluate(p);
        std::cout << (p.ColorToMove == COLOR_WHITE ? score : -score) << '\n';
    }
}
