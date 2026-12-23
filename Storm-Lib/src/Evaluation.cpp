#include "Evaluation.h"
#include "Attacks.h"
#include "Format.h"
#include "Kpk.h"

#include <algorithm>
#include <cmath>

namespace Storm
{

    // ValueType PieceSquareTables[COLOR_MAX][PIECE_COUNT][GAME_STAGE_MAX][SQUARE_MAX];
    BitBoard PassedPawnMasks[COLOR_MAX][SQUARE_MAX];
    BitBoard SupportedPawnMasks[COLOR_MAX][SQUARE_MAX];

    void InitPassedPawnMasks()
    {
        for (SquareIndex square = a1; square < SQUARE_MAX; square++)
        {
            BitBoard north = GetRay(NORTH, square);
            BitBoard south = GetRay(SOUTH, square);

            PassedPawnMasks[COLOR_WHITE][square] = north | Shift<EAST>(north) | Shift<WEST>(north);
            PassedPawnMasks[COLOR_BLACK][square] = south | Shift<EAST>(south) | Shift<WEST>(south);

            BitBoard sq = GetSquareBB(square);
            SupportedPawnMasks[COLOR_WHITE][square] =
              Shift<EAST>(sq) | Shift<WEST>(sq) | Shift<SOUTH_EAST>(sq) | Shift<SOUTH_WEST>(sq);
            SupportedPawnMasks[COLOR_BLACK][square] =
              Shift<EAST>(sq) | Shift<WEST>(sq) | Shift<NORTH_EAST>(sq) | Shift<NORTH_WEST>(sq);
        }
    }

    void InitEvaluation()
    {
        InitPassedPawnMasks();
    }

    BitBoard GetKingAttackZone(SquareIndex kingSquare)
    {
        File file = std::clamp(FileOf(kingSquare), FILE_B, FILE_G);
        Rank rank = std::clamp(RankOf(kingSquare), RANK_2, RANK_7);

        // Shift the whole 3x3 zone onto the board. King attacks exclude their
        // origin; add the shifted centre, not the original edge square.
        const SquareIndex centre = CreateSquare(file, rank);
        return GetAttacks<PIECE_KING>(centre) | centre;
    }

    template<Color C>
    void EvaluateMaterial(const Position& position, EvaluationResult& result)
    {
        int pawnCount = Popcount(position.GetPieces(C, PIECE_PAWN));
        ValueType mg = position.GetNonPawnMaterial(C) + pawnCount * PawnValueMg;
        ValueType eg = position.GetNonPawnMaterial(C) + pawnCount * PawnValueEg;
        result.Material[C][MIDGAME] = mg;
        result.Material[C][ENDGAME] = eg;
    }

    // Normalize the classical evaluation to the engine's centipawn scale.
    constexpr int ScaleClassicalScore(int score)
    {
        return score * 3 / 4;
    }

    constexpr ValueType BoundedStaticScore(int score)
    {
        // The adjacent band is reserved for search-proven mate distances.
        constexpr int limit = MateIn(MAX_PLY) - 1;
        return static_cast<ValueType>(std::clamp(score, -limit, limit));
    }

    template<Color C>
    static BitBoard PawnSpan(BitBoard pawns)
    {
        if constexpr (C == COLOR_WHITE)
        {
            pawns |= pawns << 8;
            pawns |= pawns << 16;
            pawns |= pawns << 32;
            return pawns << 8;
        }
        else
        {
            pawns |= pawns >> 8;
            pawns |= pawns >> 16;
            pawns |= pawns >> 32;
            return pawns >> 8;
        }
    }

    // Only pawn placement is part of the key. Blocked passers, king distances
    // and attack-map threats remain in the live evaluation below.
    struct PawnStructureScore
    {
        BitBoard Passed{};
        ValueType Mg{}, Eg{};
        uint8_t ShelterKingPlusOne{}; // 0 means this pawn entry has no cached king square yet.
        ValueType ShelterMg{};
    };

    struct PawnStructureEntry
    {
        BitBoard White{}, Black{};
        PawnStructureScore Side[COLOR_MAX]{};
    };

    template<Color C>
    static PawnStructureScore CalculatePawnStructureScore(const Position& position)
    {
        constexpr Color Enemy = OtherColor(C);
        const BitBoard ownPawns = position.GetPieces(C, PIECE_PAWN);
        const BitBoard enemyPawns = position.GetPieces(Enemy, PIECE_PAWN);
        const BitBoard neighbors = Shift<EAST>(ownPawns) | Shift<WEST>(ownPawns);
        const BitBoard supporters = neighbors | GetPawnAttacks<C>(ownPawns);

        // Reduce adjacent pawn occupancy to one bit per file, then
        // broadcast across all ranks for the isolated-pawn test.
        BitBoard adjacentFiles = neighbors | (neighbors >> 32);
        adjacentFiles |= adjacentFiles >> 16;
        adjacentFiles |= adjacentFiles >> 8;
        adjacentFiles = BitBoard((uint64_t(adjacentFiles) & 0xff) * uint64_t(FILE_A_BB));

        // PawnSpan excludes the starting rank, matching the old masks.
        const BitBoard doubled = ownPawns & PawnSpan<Enemy>(ownPawns);
        const BitBoard enemyStoppers = enemyPawns | Shift<EAST>(enemyPawns) | Shift<WEST>(enemyPawns);
        const BitBoard passers = ownPawns & ~doubled & ~PawnSpan<Enemy>(enemyStoppers);
        const int isolated = Popcount(ownPawns & ~adjacentFiles);
        const int extra = Popcount(doubled);
#ifdef STORM_TEXEL_TRACE
        Texel::AddPair(Texel::PawnId(MIDGAME, Texel::Isolated), C, isolated);
        Texel::AddPair(Texel::PawnId(MIDGAME, Texel::Doubled), C, extra);
#endif
        ValueType mg = IsolatedPawnValue[MIDGAME] * isolated + DoubledPawnValue[MIDGAME] * extra;
        ValueType eg = IsolatedPawnValue[ENDGAME] * isolated + DoubledPawnValue[ENDGAME] * extra;

        BitBoard pawns = ownPawns;
        while (pawns)
        {
            SquareIndex square = PopLeastSignificantBit(pawns);
#ifdef STORM_TEXEL_TRACE
            Texel::AddPair(Texel::PsqtId(MIDGAME, PIECE_PAWN - PIECE_START, RelativeSquare<OtherColor(C)>(square)), C);
#endif
            mg += GetPieceSquareValue<C, PIECE_PAWN, MIDGAME>(square);
            eg += GetPieceSquareValue<C, PIECE_PAWN, ENDGAME>(square);

            const Rank rank = RankOf(square);
            const Rank relativeRank = RelativeRank<C>(rank);
            const bool supported = bool(supporters & square);
            if (!(passers & square) && supported)
            {
#ifdef STORM_TEXEL_TRACE
                Texel::AddPair(Texel::PawnId(MIDGAME, Texel::SupportedNonpasser), C, int(relativeRank));
#endif
                mg += SupportedNonpasserValue[MIDGAME] * int(relativeRank);
                eg += SupportedNonpasserValue[ENDGAME] * int(relativeRank);
            }
        }
        return {passers, mg, eg};
    }

    static PawnStructureEntry& ProbePawnStructure(const Position& position)
    {
        // The index may collide; compare both complete pawn boards for an exact hit.
        // The zero-initialized entry is already correct for the pawnless case.
        static thread_local PawnStructureEntry cache[512];
        const BitBoard white = position.GetPieces(COLOR_WHITE, PIECE_PAWN);
        const BitBoard black = position.GetPieces(COLOR_BLACK, PIECE_PAWN);
        const uint64_t h = (uint64_t(white) ^ (uint64_t(black) * 0x9e3779b97f4a7c15ULL)) * 0xc6a4a7935bd1e995ULL;
        auto& e = cache[h >> 55];
#ifndef STORM_TEXEL_TRACE
        if (e.White != white || e.Black != black)
#endif
        // A trace must record activations even when another row had identical pawns.
        {
            e.White = white;
            e.Black = black;
            e.Side[COLOR_WHITE] = CalculatePawnStructureScore<COLOR_WHITE>(position);
            e.Side[COLOR_BLACK] = CalculatePawnStructureScore<COLOR_BLACK>(position);
        }
        return e;
    }

    template<Color C>
    void EvaluatePawns(const Position& position, EvaluationResult& result, const EvaluationData& data,
                       const PawnStructureScore& structure)
    {
        constexpr Direction Up = C == COLOR_WHITE ? NORTH : SOUTH;
        const BitBoard ownPawns = position.GetPieces(C, PIECE_PAWN);
        ValueType mg = structure.Mg, eg = structure.Eg;
        const BitBoard supporters = Shift<EAST>(ownPawns) | Shift<WEST>(ownPawns) | data.AttackedBy[C][PIECE_PAWN];
        BitBoard passers = structure.Passed;
        while (passers)
        {
            const auto square = PopLeastSignificantBit(passers);
            const auto rank = RankOf(square);
            const auto relativeRank = RelativeRank<C>(rank);
            const bool supported = bool(supporters & square);
            const BitBoard push = Shift<Up>(GetSquareBB(square));
            int passedMg = GetPassedPawnValue<C, MIDGAME>(rank);
            int passedEg = GetPassedPawnValue<C, ENDGAME>(rank);
            if (supported)
            {
                passedMg += (SupportedPassedPawn[MIDGAME] * int(relativeRank)) / 5;
                passedEg += (SupportedPassedPawn[ENDGAME] * int(relativeRank)) / 5;
            }
            if (push & position.GetPieces())
            {
                passedMg = passedMg * 2 / 3;
                passedEg = passedEg * 2 / 3;
            }
            if (relativeRank >= RANK_4)
            {
                // Evaluate a king's ability to reach the pawn's next square, not its current square.
                const SquareIndex stop = LeastSignificantBit(push);
                auto kingDistance = [stop](SquareIndex king)
                {
                    return std::max(std::abs(FileOf(king) - FileOf(stop)), std::abs(RankOf(king) - RankOf(stop)));
                };
                passedEg += (kingDistance(position.GetKingSquare(OtherColor(C))) -
                         kingDistance(position.GetKingSquare(C))) * (int(relativeRank) - 2) * 4;
            }
            mg += passedMg;
            eg += passedEg;
        }

        BitBoard safeArea = data.AttackedBy[C][PIECE_ALL] & ~data.AttackedBy[OtherColor(C)][PIECE_ALL];
        BitBoard safePawnAttacks = GetPawnAttacks<C>(position.GetPieces(C, PIECE_PAWN) & safeArea);
        BitBoard nonPawnEnemies = position.GetPieces(OtherColor(C)) & ~position.GetPieces(OtherColor(C), PIECE_PAWN);
        int threatenedPieces = Popcount(nonPawnEnemies & safePawnAttacks);

        mg += threatenedPieces * ThreatByProtectedPawn[MIDGAME];
        eg += threatenedPieces * ThreatByProtectedPawn[ENDGAME];

        BitBoard pushedSafePawnAttacks = GetPawnAttacks<C>(Shift<Up>(ownPawns) & ~position.GetPieces() & safeArea);
        int threatenedByPush = Popcount(nonPawnEnemies & pushedSafePawnAttacks);

        mg += threatenedByPush * ThreatByProtectedPushedPawn[MIDGAME];
        eg += threatenedByPush * ThreatByProtectedPushedPawn[ENDGAME];

        result.Pawns[C][MIDGAME] = mg;
        result.Pawns[C][ENDGAME] = eg;
    }

    template<Color C, Piece P>
    void ScoreThreats(const Position& position, EvaluationData& data, BitBoard attacks, SquareIndex square,
      ValueType& mg, ValueType& eg)
    {
        BitBoard threatenedPieces =
          attacks & position.GetPieces(OtherColor(C)) & ~position.GetKingSquare(OtherColor(C));
        while (threatenedPieces)
        {
            SquareIndex enemySquare = PopLeastSignificantBit(threatenedPieces);
            mg += GetThreatBonus<P, MIDGAME>(TypeOf(position.GetPieceOnSquare(enemySquare)));
            eg += GetThreatBonus<P, ENDGAME>(TypeOf(position.GetPieceOnSquare(enemySquare)));
        }
    }

    template<Color C, Piece P>
    void EvaluatePieces(const Position& position, EvaluationResult& result, EvaluationData& data)
    {
        constexpr Direction Down = C == COLOR_WHITE ? SOUTH : NORTH;

        ValueType mg = 0;
        ValueType eg = 0;

        data.AttackedBy[C][P] = ZERO_BB;

        BitBoard outpostSquares;
        if constexpr (P == PIECE_BISHOP || P == PIECE_KNIGHT)
        {
            outpostSquares = data.AttackedBy[C][PIECE_PAWN];
            outpostSquares &= OutpostZone[C];
            // Only exclude ranks that hostile pawns could challenge. Multiple
            // supported outposts on a file need not have the same pawn span.
            BitBoard span = data.AttackedBy[OtherColor(C)][PIECE_PAWN];
            if constexpr (C == COLOR_WHITE) {
                span |= span >> 8;
                span |= span >> 16;
                span |= span >> 32;
            } else {
                span |= span << 8;
                span |= span << 16;
                span |= span << 32;
            }
            outpostSquares &= ~span;
        }

        BitBoard pieces = position.GetPieces(C, P);

        if constexpr (P == PIECE_BISHOP)
        {
            // Two promoted bishops on one colour do not form a bishop pair.
            constexpr BitBoard shade = BitBoard(0xAA55AA55AA55AA55ULL);
            if ((pieces & shade) && (pieces & ~shade))
            {
                mg += BishopPairBonus[MIDGAME];
                eg += BishopPairBonus[ENDGAME];
            }
        }

        BitBoard checkSquares =
          P == PIECE_KNIGHT ? GetAttacks<PIECE_KNIGHT>(position.GetKingSquare(OtherColor(C))) :
          P == PIECE_BISHOP ? GetAttacks<PIECE_BISHOP>(position.GetKingSquare(OtherColor(C)), position.GetPieces()) :
          P == PIECE_ROOK   ? GetAttacks<PIECE_ROOK>(position.GetKingSquare(OtherColor(C)), position.GetPieces()) :
          P == PIECE_QUEEN  ? GetAttacks<PIECE_QUEEN>(position.GetKingSquare(OtherColor(C)), position.GetPieces()) :
                              ZERO_BB;

        while (pieces)
        {
            result.Stage -= GameStageWeights[P - PIECE_START];
            SquareIndex square = PopLeastSignificantBit(pieces);
#ifdef STORM_TEXEL_TRACE
            Texel::AddPair(Texel::PsqtId(MIDGAME, P - PIECE_START, RelativeSquare<OtherColor(C)>(square)), C);
#endif
            mg += GetPieceSquareValue<C, P, MIDGAME>(square);
            eg += GetPieceSquareValue<C, P, ENDGAME>(square);

            BitBoard attacks = P == PIECE_KNIGHT ? GetAttacks<PIECE_KNIGHT>(square) :
                               P == PIECE_BISHOP ? GetAttacks<PIECE_BISHOP>(square, position.GetPieces()) :
                               P == PIECE_ROOK   ? GetAttacks<PIECE_ROOK>(square, position.GetPieces()) :
                               P == PIECE_QUEEN  ? GetAttacks<PIECE_QUEEN>(square, position.GetPieces()) :
                                                   ZERO_BB;

            if (position.GetBlockersForKing(C) & square)
                attacks &= GetLineBetween(position.GetKingSquare(C), square);

            data.AttackedBy[C][P] |= attacks;
            data.AttackedByTwice[C] |= data.AttackedBy[C][PIECE_ALL] & attacks;
            data.AttackedBy[C][PIECE_ALL] |= attacks;

            attacks &= data.MobilityArea[C];

            int reachableSquares = Popcount(attacks);
#ifdef STORM_TEXEL_TRACE
            Texel::AddPair(Texel::MobilityId(MIDGAME, P - PIECE_KNIGHT, reachableSquares), C);
#endif
            mg += GetMobilityBonus<P, MIDGAME>(reachableSquares);
            eg += GetMobilityBonus<P, ENDGAME>(reachableSquares);

            if constexpr (P != PIECE_QUEEN)
            {
                ScoreThreats<C, P>(position, data, attacks, square, mg, eg);
            }

            if constexpr (P == PIECE_BISHOP || P == PIECE_KNIGHT)
            {
                if (outpostSquares & square)
                {
                    // Knight/Bishop on outpost square
                    mg += OutpostBonus[P == PIECE_KNIGHT ? 0 : 1];
                    eg += OutpostBonus[P == PIECE_KNIGHT ? 0 : 1];
                }
                else if (outpostSquares & attacks)
                {
                    // Knight/Bishop threatening to go to outpost square
                    mg += OutpostBonus[P == PIECE_KNIGHT ? 0 : 1] / 2;
                    eg += OutpostBonus[P == PIECE_KNIGHT ? 0 : 1] / 2;
                }

                if (Shift<Down>(position.GetPieces(C, PIECE_PAWN)) & square &
                    InFrontOrEqual<C>(RelativeRank<C>(RANK_3)))
                    mg += MinorBehindPawnBonus;

                if constexpr (P == PIECE_BISHOP)
                {
                    if (MoreThanOne(GetAttacks<PIECE_BISHOP>(square, position.GetPieces(PIECE_PAWN)) & Center))
                        mg += BishopTargetingCenterBonus;
                }
            }
            if constexpr (P == PIECE_ROOK)
            {
                int pawnCountOnFile = Popcount(FILE_MASKS[FileOf(square)] & position.GetPieces(PIECE_PAWN));
                if (pawnCountOnFile < 2)
                {
                    mg += RookOnOpenFileBonus[pawnCountOnFile == 0 ? 0 : 1][MIDGAME];
                    eg += RookOnOpenFileBonus[pawnCountOnFile == 0 ? 0 : 1][ENDGAME];
                }
            }
            if constexpr (P == PIECE_QUEEN)
            {
                BitBoard pinners;
                if (position.GetSliderBlockers(
                      position.GetPieces(OtherColor(C), PIECE_ROOK, PIECE_BISHOP), square, &pinners))
                {
                    mg += QueenXRayed[MIDGAME];
                    eg += QueenXRayed[ENDGAME];
                }
            }

            BitBoard kingAttacks = attacks & (data.KingAttackZone[OtherColor(C)] | checkSquares);
            if (kingAttacks)
            {
                int attackCount = Popcount(kingAttacks & data.KingAttackZone[OtherColor(C)]);
                data.AttackerCount[C]++;
                data.AttackUnits[C] += attackCount * GetAttackWeight(P);

                BitBoard checkingMoves = attacks & checkSquares;
                data.CheckSquares[C] |= checkingMoves;
                data.AttackUnits[C] += Popcount(checkingMoves) * CheckThreatWeight;
            }
        }

        result.SetPieceEval<C, P>(mg, eg);
    }

    // A pawn that takes away a king escape matters more when a rook or bishop
    // is already working against the king. Pawn shelter and cheap attack counts
    // cannot see this interaction reliably, especially without queens.
    template<Color C>
    int KingConfinement(const Position& position, const EvaluationData& data, SquareIndex kingSquare)
    {
        constexpr Color Enemy = OtherColor(C);
        constexpr BitBoard advancedRanks = InFrontOrEqual<Enemy>(RelativeRank<Enemy>(RANK_5));
        const BitBoard advancedPawns = position.GetPieces(Enemy, PIECE_PAWN) & advancedRanks;
        const BitBoard ring = data.AttackedBy[C][PIECE_KING];
        const BitBoard escapes = ring & ~position.GetPieces(C);
        const BitBoard pawnEscapes = GetPawnAttacks<Enemy>(advancedPawns) & escapes;
        if (!pawnEscapes)
            return 0;

        // Count pressure on distinct local squares, not the number of rays.
        // Use the existing occupancy- and pin-aware maps; a slider behind a
        // blocker cannot contribute pressure past the blocker.
        const BitBoard pressure = (data.AttackedBy[Enemy][PIECE_ROOK] | data.AttackedBy[Enemy][PIECE_BISHOP]) &
                                  (ring | kingSquare) & ~position.GetPieces(Enemy);
        if (!pressure)
            return 0;

        // Test actual king destinations with the current king removed from
        // occupancy, including vacated-ray x-rays. Attackers pinned to their
        // own king still forbid a king move. Never count a square that the
        // pawn and a second kind of attacker both deny.
        const BitBoard occupiedWithoutKing = position.GetPieces() & ~kingSquare;
        int lost = 0;
        BitBoard targets = pawnEscapes;
        while (targets)
        {
            const SquareIndex target = PopLeastSignificantBit(targets);
            const BitBoard attackers = position.GetAttackersTo(target, Enemy, occupiedWithoutKing);
            if (!(attackers & ~advancedPawns))
                ++lost;
        }
        if (!lost)
            return 0;

        int safe = 0;
        targets = escapes & ~pawnEscapes;
        while (targets)
        {
            const SquareIndex target = PopLeastSignificantBit(targets);
            if (!position.GetAttackersTo(target, Enemy, occupiedWithoutKing) && ++safe >= 4)
                return 0;
        }

        // A mobile king is not confined. Cap both factors and keep the bonus
        // well below a pawn. King flight is at least as relevant after trades.
        const int pressureSquares = std::min(3, Popcount(pressure));
        return std::min(2, lost) * (8 + 8 * pressureSquares) * (4 - safe) / 4;
    }

    // The shelter and storm depend only on both pawn boards and this king's
    // square. Attack units, flight squares and confinement remain live below.
    template<Color C>
    static ValueType PawnShelter(const Position& position, SquareIndex kingSquare, PawnStructureScore& structure)
    {
        const uint8_t key = uint8_t(kingSquare) + 1;
        if (structure.ShelterKingPlusOne == key)
            return structure.ShelterMg;
        ValueType mg = 0;
        const File kingFile = FileOf(kingSquare);
        const Rank kingRank = RankOf(kingSquare);
        const BitBoard pawnMask = InFrontOrEqual<C>(kingRank);

        // King Shield
        File kingFileCenter = std::clamp(kingFile, FILE_B, FILE_G);
        for (File file = File(kingFileCenter - 1); file <= kingFileCenter + 1; file++)
        {
            BitBoard pawns = position.GetPieces(C, PIECE_PAWN) & FILE_MASKS[file] & pawnMask;
            if (pawns)
            {
                SquareIndex advancedPawn = FrontmostSquare<C>(pawns);

                // PawnShield indexed relative to black
                SquareIndex index = CreateSquare(file, RelativeRank<C>(RankOf(advancedPawn)));
                mg += PawnShield[index];
            }
            else
            {
                // Special value used when there is no pawn
                mg += PawnShield[CreateSquare(file, RANK_1)];
            }

            BitBoard enemyPawns = position.GetPieces(OtherColor(C), PIECE_PAWN) & FILE_MASKS[file] & pawnMask;
            while (enemyPawns)
            {
                SquareIndex square = PopLeastSignificantBit(enemyPawns);
                bool unopposed = pawns == ZERO_BB;
                SquareIndex index = CreateSquare(file, RelativeRank<C>(RankOf(square)));
                mg += PawnStorm[unopposed][index];
            }
        }

        structure.ShelterKingPlusOne = key;
        structure.ShelterMg = mg;
        return mg;
    }

    template<Color C>
    void EvaluateKingSafety(const Position& position, EvaluationResult& result, EvaluationData& data, PawnStructureScore& structure)
    {
        int mg = 0;
        int eg = 0;

        SquareIndex kingSquare = position.GetKingSquare(C);

        BitBoard safeChecks = data.CheckSquares[OtherColor(C)] & ~position.GetPieces(OtherColor(C));
        safeChecks &=
          ~data.AttackedBy[C][PIECE_ALL] | (data.AttackedByTwice[OtherColor(C)] & ~data.AttackedByTwice[C] &
                                             (data.AttackedBy[C][PIECE_KING] | data.AttackedBy[C][PIECE_QUEEN]));
        if (safeChecks)
        {
            data.AttackerCount[OtherColor(C)]++;
            data.AttackUnits[OtherColor(C)] += Popcount(safeChecks) * SafeCheckWeight;
        }

        // Promoted attackers can push squared danger (and the total) beyond a short.
        int danger = data.AttackUnits[OtherColor(C)] * data.AttackUnits[OtherColor(C)] *
                     AttackerCountScaling[std::min(data.AttackerCount[OtherColor(C)], MaxAttackerCount - 1)] /
                     MaxAttackerCount;
        if (!position.GetPieces(OtherColor(C), PIECE_QUEEN))
            danger = std::max(danger - 100, 0);
        const int confinement = KingConfinement<C>(position, data, kingSquare);
        mg -= danger + confinement * 3 / 4;
        eg -= danger / 8 + confinement;

        mg += PawnShelter<C>(position, kingSquare, structure);

#ifdef STORM_TEXEL_TRACE
        Texel::AddPair(Texel::PsqtId(MIDGAME, PIECE_KING - PIECE_START, RelativeSquare<OtherColor(C)>(kingSquare)), C);
#endif
        mg += GetPieceSquareValue<C, PIECE_KING, MIDGAME>(kingSquare);
        eg += GetPieceSquareValue<C, PIECE_KING, ENDGAME>(kingSquare);

        result.KingSafety[C][MIDGAME] = mg;
        result.KingSafety[C][ENDGAME] = eg;
    }

    template<Color C>
    void EvaluateSpace(const Position& position, EvaluationResult& result, const EvaluationData& data)
    {
        constexpr BitBoard SpaceMask = C == COLOR_WHITE ? (CenterFiles & (RANK_2_BB | RANK_3_BB | RANK_4_BB)) :
                                                          (CenterFiles & (RANK_7_BB | RANK_6_BB | RANK_5_BB));
        constexpr Direction Down = C == COLOR_WHITE ? SOUTH : NORTH;

        ValueType mg = 0;
        ValueType eg = 0;

        if (position.GetNonPawnMaterial() > 5900)
        {
            BitBoard safe =
              SpaceMask & ~position.GetPieces(C, PIECE_PAWN) & ~data.AttackedBy[OtherColor(C)][PIECE_PAWN];
            BitBoard behind = position.GetPieces(C, PIECE_PAWN);
            behind |= Shift<Down>(behind);
            behind |= Shift<Down>(behind);
            behind |= Shift<Down>(behind);

            int count = Popcount(safe) + Popcount(behind & safe & ~data.AttackedBy[OtherColor(C)][PIECE_ALL]);
            int weight = Popcount(position.GetPieces(C));
            mg = GetSpaceValue(weight, count);
        }

        result.Space[C][MIDGAME] = mg;
        result.Space[C][ENDGAME] = eg;
    }

    template<Color C>
    void InitEvaluationData(const Position& position, EvaluationData& data)
    {
        data.KingAttackZone[C] = GetKingAttackZone(position.GetKingSquare(C));
        data.AttackerCount[C] = 0;
        data.AttackUnits[C] = 0;
        data.CheckSquares[C] = ZERO_BB;

        data.AttackedBy[C][PIECE_KING] = GetAttacks<PIECE_KING>(position.GetKingSquare(C));
        data.AttackedBy[C][PIECE_PAWN] = GetPawnAttacks<C>(position.GetPieces(C, PIECE_PAWN));
        data.AttackedByTwice[C] = data.AttackedBy[C][PIECE_PAWN] & data.AttackedBy[C][PIECE_KING];
        data.AttackedBy[C][PIECE_ALL] = data.AttackedBy[C][PIECE_PAWN] | data.AttackedBy[C][PIECE_KING];
    }

    template<Color C>
    void PostInitEvaluationData(const Position& position, EvaluationData& data)
    {
        data.MobilityArea[C] =
          ~(position.GetPieces(C, PIECE_PAWN) | data.AttackedBy[OtherColor(C)][PIECE_PAWN] | position.GetKingSquare(C));
    }

    static bool IsWrongBishopCornerFortress(const Position& position, BitBoard pawn)
    {
        if (!(pawn & (FILE_A_BB | FILE_H_BB)))
            return false;
        const BitBoard bishops = position.GetPieces(PIECE_BISHOP);
        if (!bishops || MoreThanOne(bishops) ||
            position.GetPieces() != (position.GetPieces(PIECE_KING) | pawn | bishops))
            return false;

        const SquareIndex pawnSquare = LeastSignificantBit(pawn);
        if (RankOf(pawnSquare) < RANK_2 || RankOf(pawnSquare) > RANK_7)
            return false;
        const Color attacker = position.GetPieceOnSquare(pawnSquare) == WHITE_PAWN ? COLOR_WHITE : COLOR_BLACK;
        if (!(bishops & position.GetPieces(attacker)))
            return false;

        // A defending king cannot be evicted from a rook pawn's promotion
        // corner by a lone bishop that never attacks that color complex.
        const SquareIndex corner = CreateSquare(FileOf(pawnSquare), attacker == COLOR_WHITE ? RANK_8 : RANK_1);
        constexpr BitBoard dark = BitBoard(0xAA55AA55AA55AA55ULL);
        // The bare king also holds from any square adjacent to the corner.
        // Neither a wrong-coloured bishop nor a rook pawn attacks the corner.
        // Two neighbours of a corner touch, so the attacking king cannot
        // guard it while the defending king is next to it. Even an immediate
        // promotion there is undefended and can be captured.
        const BitBoard cornerZone = GetSquareBB(corner) | GetAttacks<PIECE_KING>(corner);
        return (cornerZone & position.GetKingSquare(OtherColor(attacker))) &&
               bool(bishops & dark) != bool(GetSquareBB(corner) & dark);
    }

#if defined(__linux__) && defined(__GLIBC__) && defined(__x86_64__) && defined(__GNUC__) && !defined(__clang__) && \
  __GNUC__ >= 6 && !defined(__POPCNT__)
    // The portable x86-64 build otherwise pays for software population counts in every evaluation.
    // GCC resolves one function at load time; its default clone still works on CPUs without POPCNT.
    // Flatten the local helpers so their bit counts inherit the selected target as well.
    __attribute__((target_clones("popcnt", "default"), flatten))
#endif
    EvaluationResult EvaluateDetailed(const Position& position)
    {
#ifdef STORM_TEXEL_TRACE
        Texel::Current = {};
#endif
        EvaluationResult result;
        result.Stage = GameStageMax;
        const BitBoard allPawns = position.GetPieces(PIECE_PAWN);
        if (allPawns && !MoreThanOne(allPawns))
        {
            result.IsKpkDraw = IsTheoreticalKpkDraw(position);
            result.IsWrongBishopDraw = IsWrongBishopCornerFortress(position, allPawns);
        }

        EvaluationData data;
        InitEvaluationData<COLOR_WHITE>(position, data);
        InitEvaluationData<COLOR_BLACK>(position, data);
        PostInitEvaluationData<COLOR_WHITE>(position, data);
        PostInitEvaluationData<COLOR_BLACK>(position, data);

        EvaluateMaterial<COLOR_WHITE>(position, result);
        EvaluateMaterial<COLOR_BLACK>(position, result);

        EvaluatePieces<COLOR_WHITE, PIECE_KNIGHT>(position, result, data);
        EvaluatePieces<COLOR_BLACK, PIECE_KNIGHT>(position, result, data);
        EvaluatePieces<COLOR_WHITE, PIECE_BISHOP>(position, result, data);
        EvaluatePieces<COLOR_BLACK, PIECE_BISHOP>(position, result, data);
        EvaluatePieces<COLOR_WHITE, PIECE_ROOK>(position, result, data);
        EvaluatePieces<COLOR_BLACK, PIECE_ROOK>(position, result, data);
        EvaluatePieces<COLOR_WHITE, PIECE_QUEEN>(position, result, data);
        EvaluatePieces<COLOR_BLACK, PIECE_QUEEN>(position, result, data);

        // Promotions can create more non-pawn material than the initial
        // array. A tapered evaluation interpolates, never extrapolates.
        result.Stage = std::max(0, result.Stage);
        auto& pawnStructure = ProbePawnStructure(position);
        EvaluatePawns<COLOR_WHITE>(position, result, data, pawnStructure.Side[COLOR_WHITE]);
        EvaluatePawns<COLOR_BLACK>(position, result, data, pawnStructure.Side[COLOR_BLACK]);

        EvaluateKingSafety<COLOR_WHITE>(position, result, data, pawnStructure.Side[COLOR_WHITE]);
        EvaluateKingSafety<COLOR_BLACK>(position, result, data, pawnStructure.Side[COLOR_BLACK]);

        // In exactly KBN versus K, drive the bare king toward a corner
        // matching the bishop, and bring our king close enough to contain it.
        // This guides conversion; it is not a win adjudication (pieces can hang).
        if (!allPawns && Popcount(position.GetPieces()) == 4 &&
            position.GetPieces(PIECE_BISHOP) && position.GetPieces(PIECE_KNIGHT))
        {
            const Color strong = position.GetPieces(COLOR_WHITE, PIECE_BISHOP) ? COLOR_WHITE : COLOR_BLACK;
            if (position.GetPieces(strong, PIECE_KNIGHT))
            {
                const auto strongKing = position.GetKingSquare(strong);
                const auto bareKing = position.GetKingSquare(OtherColor(strong));
                const auto bishop = LeastSignificantBit(position.GetPieces(PIECE_BISHOP));
                const int file = FileOf(bareKing), rank = RankOf(bareKing);
                // Reflect one file axis for a light-square bishop: in that
                // orientation the matching corners are always (0,0) and (7,7).
                const int normalizedFile = ((int(FileOf(bishop)) + int(RankOf(bishop))) & 1) ? 7 - file : file;
                const int cornerDistance = std::min(normalizedFile + rank, 14 - normalizedFile - rank);
                const int kingDistance =
                  std::max(std::abs(int(FileOf(strongKing)) - file), std::abs(int(RankOf(strongKing)) - rank));
                result.KingSafety[strong][ENDGAME] += 48 * (7 - cornerDistance) + 18 * (7 - kingDistance);
            }
        }

        // Unlike bishop-and-knight, an opposite-colour bishop pair can
        // mate in any corner. Keep the attacking king nearby and reduce
        // the bare king's room instead of shuffling the bishops aimlessly.
        if (!allPawns && Popcount(position.GetPieces()) == 4)
        {
            const BitBoard bishops = position.GetPieces(PIECE_BISHOP);
            constexpr BitBoard dark = BitBoard(0xAA55AA55AA55AA55ULL);
            if ((bishops & dark) && (bishops & ~dark) &&
                (bishops == position.GetPieces(COLOR_WHITE, PIECE_BISHOP) ||
                 bishops == position.GetPieces(COLOR_BLACK, PIECE_BISHOP)))
            {
                const Color strong = position.GetPieces(COLOR_WHITE, PIECE_BISHOP) ? COLOR_WHITE : COLOR_BLACK;
                const auto strongKing = position.GetKingSquare(strong);
                const auto bareKing = position.GetKingSquare(OtherColor(strong));
                const int file = FileOf(bareKing), rank = RankOf(bareKing);
                const int cornerDistance = std::min(file, 7 - file) + std::min(rank, 7 - rank);
                const int kingDistance =
                  std::max(std::abs(int(FileOf(strongKing)) - file), std::abs(int(RankOf(strongKing)) - rank));
                result.KingSafety[strong][ENDGAME] += 48 * (6 - cornerDistance) + 18 * (7 - kingDistance);
            }
        }

        // In an exact queen versus knight conversion, contain the
        // defender and restrict the knight rather than just checking.
        if (!allPawns && Popcount(position.GetPieces()) == 4 &&
            position.GetPieces(PIECE_QUEEN) && position.GetPieces(PIECE_KNIGHT))
        {
            const Color strong = position.GetPieces(COLOR_WHITE, PIECE_QUEEN) ? COLOR_WHITE : COLOR_BLACK;
            const Color weak = OtherColor(strong);
            if (position.GetPieces(weak, PIECE_KNIGHT))
            {
                const auto sk = position.GetKingSquare(strong);
                const auto wk = position.GetKingSquare(weak);
                const auto q = LeastSignificantBit(position.GetPieces(strong, PIECE_QUEEN));
                const auto n = LeastSignificantBit(position.GetPieces(weak, PIECE_KNIGHT));
                const auto gap = [](SquareIndex a, SquareIndex b) {
                    return std::max(std::abs(int(FileOf(a)) - int(FileOf(b))), std::abs(int(RankOf(a)) - int(RankOf(b))));
                };
                const int f = FileOf(wk), r = RankOf(wk);
                const int edge = std::min({f, r, 7 - f, 7 - r});
                const BitBoard escape = GetAttacks<PIECE_KNIGHT>(n) & ~wk &
                                        ~GetAttacks<PIECE_KING>(sk) &
                                        ~GetAttacks<PIECE_QUEEN>(q, position.GetPieces());
                result.KingSafety[strong][ENDGAME] +=
                  38 * (3 - edge) + 20 * (7 - gap(sk, wk)) + 10 * gap(n, wk) + 8 * (8 - Popcount(escape));
            }
        }

        EvaluateSpace<COLOR_WHITE>(position, result, data);
        EvaluateSpace<COLOR_BLACK>(position, result, data);

        result.Initiative = InitiativeBonuses[0] * Popcount(allPawns) +
                            InitiativeBonuses[1] * ((allPawns & QueensideMask) && (allPawns & KingsideMask)) +
                            InitiativeBonuses[2] * (Popcount(position.GetPieces() & ~allPawns) == 2) -
                            InitiativeBonuses[3];

        return result;
    }

    ValueType Evaluate(const Position& position)
    {
        const auto detailed = EvaluateDetailed(position);
        const int eval = ScaleClassicalScore(detailed.Result(position.ColorToMove));
        const int timeScale = 100 - std::clamp(position.HalfTurnsSinceCaptureOrPush, 0, 100);
#ifdef STORM_TEXEL_TRACE
        auto& trace = Texel::Current;
        trace.totals[0] = detailed.GetRawTotal<COLOR_WHITE, MIDGAME>();
        trace.totals[1] = detailed.GetRawTotal<COLOR_WHITE, ENDGAME>();
        trace.totals[2] = detailed.GetRawTotal<COLOR_BLACK, MIDGAME>();
        trace.totals[3] = detailed.GetRawTotal<COLOR_BLACK, ENDGAME>();
        trace.stage = detailed.Stage;
        trace.initiative = detailed.Initiative;
        trace.timeScale = timeScale;
        trace.limit = MateIn(MAX_PLY) - 1;
        trace.forcedDraw = detailed.IsKpkDraw || detailed.IsWrongBishopDraw;
#endif
        return BoundedStaticScore(eval * timeScale / 100);
    }

    // =================================================================================================================================
    //  FORMATTING
    // =================================================================================================================================

    std::string FormatScore(int score, int maxPlaces)
    {
        int places = 1;
        if (std::abs(score) > 0)
            places = (int)log10(std::abs(score)) + 1;
        if (score < 0)
            places++;
        int spaces = maxPlaces - places;
        int left = spaces / 2;
        int right = spaces / 2;
        if (spaces % 2 == 1)
            left++;

        std::string result = "";
        for (int i = 0; i < left; i++)
            result += ' ';
        result += std::to_string(score);
        for (int i = 0; i < right; i++)
            result += ' ';
        return result;
    }

    std::string FormatEvaluation(const EvaluationResult& result)
    {
        return FormatEvaluation(result, COLOR_WHITE);
    }

    std::string FormatEvaluation(const EvaluationResult& result, Color sideToMove)
    {
        constexpr int SCORE_LENGTH = 6;

        int totals[COLOR_MAX][GAME_STAGE_MAX];
        totals[COLOR_WHITE][MIDGAME] = result.GetTotal<COLOR_WHITE, MIDGAME>();
        totals[COLOR_WHITE][ENDGAME] = result.GetTotal<COLOR_WHITE, ENDGAME>();
        totals[COLOR_BLACK][MIDGAME] = result.GetTotal<COLOR_BLACK, MIDGAME>();
        totals[COLOR_BLACK][ENDGAME] = result.GetTotal<COLOR_BLACK, ENDGAME>();

#define FORMAT_TABLE_ROW(Score, Length) \
    (FormatScore(Score[COLOR_WHITE][MIDGAME], Length) + " " + FormatScore(Score[COLOR_WHITE][ENDGAME], Length) + \
      " | " + FormatScore(Score[COLOR_BLACK][MIDGAME], Length) + " " + \
      FormatScore(Score[COLOR_BLACK][ENDGAME], Length) + " | " + \
      FormatScore(Score[COLOR_WHITE][MIDGAME] - Score[COLOR_BLACK][MIDGAME], Length) + " " + \
      FormatScore(Score[COLOR_WHITE][ENDGAME] - Score[COLOR_BLACK][ENDGAME], Length))
        std::string format = "";
        format += "       Term     |     White     |     Black     |     Total     \n";
        format += "                |   MG     EG   |   MG     EG   |   MG     EG   \n";
        format += " ---------------+---------------+---------------+---------------\n";
        format += "       Material | " + FORMAT_TABLE_ROW(result.Material, SCORE_LENGTH) + '\n';
        format += "          Pawns | " + FORMAT_TABLE_ROW(result.Pawns, SCORE_LENGTH) + '\n';
        format += "        Knights | " + FORMAT_TABLE_ROW(result.Knights, SCORE_LENGTH) + '\n';
        format += "        Bishops | " + FORMAT_TABLE_ROW(result.Bishops, SCORE_LENGTH) + '\n';
        format += "          Rooks | " + FORMAT_TABLE_ROW(result.Rooks, SCORE_LENGTH) + '\n';
        format += "         Queens | " + FORMAT_TABLE_ROW(result.Queens, SCORE_LENGTH) + '\n';
        format += "    King Safety | " + FORMAT_TABLE_ROW(result.KingSafety, SCORE_LENGTH) + '\n';
        format += "          Space | " + FORMAT_TABLE_ROW(result.Space, SCORE_LENGTH) + '\n';
        format += " ---------------+---------------+---------------+--------------\n";
        format += "          Total | " + FORMAT_TABLE_ROW(totals, SCORE_LENGTH) + "\n";
        format += "\n";
        format += "Game stage: " + std::to_string(result.Stage) + " / " + std::to_string(GameStageMax) + '\n';
        if (result.IsKpkDraw)
            format += "KPK table: theoretical draw\n";
        if (result.IsWrongBishopDraw)
            format += "Wrong bishop and rook pawn: corner fortress draw\n";
        // Keep White POV, but award tempo to the side actually on move.
        // This reports the bounded static score, before any halfmove-clock damping.
        const auto stm = BoundedStaticScore(ScaleClassicalScore(result.Result(sideToMove)));
        format += "Total evaluation: " + std::to_string(sideToMove == COLOR_WHITE ? stm : -stm) + " (white side)";
        return format;
#undef FORMAT_TABLE_ROW
    }

}
