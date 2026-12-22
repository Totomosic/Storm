// Offline outcome tuner ABI v1. A candidate header is an explicit build input,
// never a runtime input. Ordinary engine builds do not include this header.
#pragma once
#ifdef STORM_TEXEL_WEIGHTS_HEADER
#include STORM_TEXEL_WEIGHTS_HEADER
#endif
namespace Storm::Texel
{
    constexpr int PsqtCount = 6 * 64;
    // Knight, bishop, rook, queen: exactly their geometrically possible mobility counts.
    constexpr int MobilitySizes[] = {9, 14, 15, 28};
    constexpr int MobilityBase[] = {PsqtCount, PsqtCount + 9, PsqtCount + 23, PsqtCount + 38};
    constexpr int PawnBase = PsqtCount + 66;
    enum PawnFeature { Isolated, Doubled, SupportedNonpasser, PawnCount };
    constexpr int Stride = PawnBase + PawnCount, Count = 2 * Stride;
    constexpr int PsqtId(int stage, int pieceOffset, int tableSquare)
    {
        return stage * Stride + 64 * pieceOffset + tableSquare;
    }
    constexpr int MobilityId(int stage, int knightOffset, int reachable)
    {
        return stage * Stride + MobilityBase[knightOffset] + reachable;
    }
    constexpr int PawnId(int stage, PawnFeature f) { return stage * Stride + PawnBase + f; }
#ifdef STORM_TEXEL_WEIGHTS_HEADER
    static_assert(sizeof(TexelCandidate::Weights) / sizeof(TexelCandidate::Weights[0]) == Count,
                  "candidate size does not match Storm Texel schema v1");
    // Keep additive component sums inside Storm's existing int16_t evaluation
    // storage even with promoted armies or 8 advanced connected pawns.
    constexpr bool WeightsInRange()
    {
        for (int i = 0; i < Count; ++i)
        {
            const int limit = i % Stride >= PawnBase ? 300 : 512;
            if (TexelCandidate::Weights[i] < -limit || TexelCandidate::Weights[i] > limit) return false;
        }
        return true;
    }
    static_assert(WeightsInRange(), "candidate exceeds schema v1 safe integer weight bounds");
#endif
#ifdef STORM_TEXEL_TRACE
    struct Record
    {
        int coeff[Count][2]{};
        int totals[4]{};
        int stage{}, initiative{}, timeScale{}, limit{};
        bool forcedDraw{};
    };
    inline thread_local Record Current;
    // All v1 features enter both stage totals using the same activation count.
    inline void AddPair(int mgId, int c, int count = 1)
    {
        Current.coeff[mgId][c] += count;
        Current.coeff[mgId + Stride][c] += count;
    }
#endif
}
