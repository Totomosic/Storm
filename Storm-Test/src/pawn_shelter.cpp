#include "catch_amalgamated.hpp"
#include "Storm.h"
#include <algorithm>

namespace
{
    using namespace Storm;

    template<Color C>
    int ShelterOracle(const Position& p)
    {
        // Independent mailbox oracle for pawn/king-only positions: no attack
        // units, safe checks or piece confinement can affect king safety here.
        const auto king = p.GetKingSquare(C);
        const int center = std::clamp(int(FileOf(king)), 1, 6);
        int score = GetPieceSquareValue<C, PIECE_KING, MIDGAME>(king);
        for (int f = center-1; f <= center+1; ++f)
        {
            int farthest = -1;
            for (int r = RelativeRank<C>(RankOf(king)); r < 8; ++r)
            {
                const auto square = CreateSquare(File(f), RelativeRank<C>(Rank(r)));
                if (p.GetPieceOnSquare(square) == CreatePiece(PIECE_PAWN,C))
                    farthest = r;
            }
            score += PawnShield[CreateSquare(File(f), Rank(farthest < 0 ? 0 : farthest))];
            for (int r = RelativeRank<C>(RankOf(king)); r < 8; ++r)
            {
                const auto square = CreateSquare(File(f), RelativeRank<C>(Rank(r)));
                if (p.GetPieceOnSquare(square) == CreatePiece(PIECE_PAWN,OtherColor(C)))
                    score += PawnStorm[farthest < 0][CreateSquare(File(f), Rank(r))];
            }
        }
        return score;
    }
}

TEST_CASE("Pawn shelter depends on both pawn boards and each king square", "[ClassicalPawns]")
{
    using namespace Storm;
    Init();
    const char* cases[] = {
        "5k2/1pp1p1p1/8/8/8/8/2PP1P2/4K3 w - - 0 1",
        "5k2/1pp1p1p1/8/8/8/8/2PP1P2/5K2 w - - 0 1",
        "5k2/1pp1p1p1/8/8/8/4K3/2PP1P2/8 w - - 0 1",
        "1k6/1pp1p1p1/8/8/8/4K3/2PP1P2/8 w - - 0 1",
        "1k6/1pp3p1/4p3/8/8/4K3/2PP1P2/8 w - - 0 1",
        "1k6/1pp3p1/4p3/8/8/3PK3/2P2P2/8 w - - 0 1",
        "7k/8/8/8/8/8/8/K7 w - - 0 1",
        "7k/8/8/8/8/8/8/2K5 w - - 0 1",
        "8/5k2/8/8/8/8/8/2K5 w - - 0 1",
    };
    for (int pass=0; pass<2; ++pass)
        for (const char* fen : cases)
        {
            const auto p = CreatePositionFromFEN(fen);
            auto eval = EvaluateDetailed(p);
            REQUIRE(eval.KingSafety[COLOR_WHITE][MIDGAME] == ShelterOracle<COLOR_WHITE>(p));
            REQUIRE(eval.KingSafety[COLOR_BLACK][MIDGAME] == ShelterOracle<COLOR_BLACK>(p));
        }
}
