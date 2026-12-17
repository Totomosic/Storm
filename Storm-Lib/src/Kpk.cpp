#include "Kpk.h"
#include "KpkIndex.h"

namespace Storm
{
    namespace
    {
        using namespace KpkDetail;
        constexpr uint64_t KpkWinWords[] = {
#include "KpkTable.inc"
        };
        static_assert(sizeof(KpkWinWords) * 8 == KpkSize);
    }

    bool IsTheoreticalKpkDraw(const Position& position)
    {
        const BitBoard pawns = position.GetPieces(PIECE_PAWN);
        if (!pawns || MoreThanOne(pawns) || position.GetPieces() != (pawns | position.GetPieces(PIECE_KING)))
            return false;
        SquareIndex pawn = LeastSignificantBit(pawns);
        const Color pawnSide = position.GetPieceOnSquare(pawn) == WHITE_PAWN ? COLOR_WHITE : COLOR_BLACK;
        SquareIndex attacker = position.GetKingSquare(pawnSide);
        SquareIndex defender = position.GetKingSquare(OtherColor(pawnSide));
        const unsigned flips = (pawnSide == COLOR_BLACK ? 56 : 0) | (FileOf(pawn) > FILE_D ? 7 : 0);
        pawn = SquareIndex(unsigned(pawn) ^ flips);
        if (RankOf(pawn) < RANK_2 || RankOf(pawn) > RANK_7)
            return false;
        const KpkPosition normalized{SquareIndex(unsigned(attacker) ^ flips),
          SquareIndex(unsigned(defender) ^ flips),
          pawn,
          position.ColorToMove == pawnSide};
        const unsigned index = normalized.Index();
        return !(KpkWinWords[index / 64] & (uint64_t{1} << (index % 64)));
    }
}
