#pragma once

#include "Types.h"

namespace Storm::KpkDetail
{
    // White is the pawn side. Mirror files E–H into A–D.
    constexpr int KpkSize = 2 * 64 * 64 * 6 * 4;

    struct KpkPosition
    {
        SquareIndex Attacker, Defender, Pawn;
        bool AttackerToMove;

        unsigned Index() const
        {
            return (((unsigned(RankOf(Pawn)) - RANK_2) * 4 + unsigned(FileOf(Pawn))) * 64 +
                     unsigned(Attacker)) * 128 + 2 * unsigned(Defender) + AttackerToMove;
        }

        static KpkPosition FromIndex(unsigned i)
        {
            const unsigned pawnIndex = i >> 13;
            return {SquareIndex((i >> 7) & 63),
              SquareIndex((i >> 1) & 63),
              CreateSquare(File(pawnIndex & 3), Rank(RANK_2 + (pawnIndex >> 2))),
              bool(i & 1)};
        }
    };

}
