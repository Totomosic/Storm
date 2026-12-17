#pragma once
#include <algorithm>
#include "Types.h"
#include "EvalConstants.h"
#include "MoveGeneration.h"

#ifdef SWIG
#define STORM_API
#define ValueType int16_t
#endif

namespace Storm
{

    constexpr int AspirationWindowDepth = 4;
    constexpr ValueType InitialAspirationWindow = 15;

    constexpr ValueType RazorMargin = 200;
    constexpr int RazorDepth = 3;

    constexpr ValueType GetFutilityMargin(int depth)
    {
        return 80 * depth;
    }
    constexpr int FutilityDepth = 6;

    constexpr int GetNullMoveDepthReduction(int depth, ValueType eval, ValueType beta)
    {
        return depth / 4 + 3 + std::min((eval - beta) / 80, 3);
    }
    constexpr int NullMoveDepth = 2;

    constexpr int LmrDepth = 3;
    constexpr int LmrMoveIndex = 2;

    extern int LmrReductions[MAX_PLY + 1][MAX_MOVES + 1];

    template<bool IsPvNode>
    inline int GetLmrReduction(bool improving, int depth, int moveIndex)
    {
        return std::max(LmrReductions[std::clamp(depth, 0, MAX_PLY)][std::clamp(moveIndex, 0, MAX_MOVES)] -
                          IsPvNode - improving, 0);
    }

    constexpr int SingularExtensionDepth = 8;
    constexpr int SingularDepthTolerance = 3;

    constexpr int GetSingularDepth(int depth)
    {
        return depth / 2;
    }

    constexpr ValueType GetSingularBeta(ValueType value, int depth)
    {
        return value - depth;
    }

    constexpr int16_t GetHistoryValue(int depth)
    {
        return (std::min(depth, 16) * std::min(depth, 16)) * 32;
    }

    constexpr int CmhPruneDepth = 3;

    constexpr int ProbCutDepth = 5;
    constexpr int ProbCutMargin = 100;
    constexpr ValueType GetProbCutBeta(ValueType beta, bool improving)
    {
        return beta + ProbCutMargin - 20 * improving;
    }

    // Skill

    constexpr int GetMultiPv(int skillLevel)
    {
        return skillLevel >= 20 ? 1 : ((20 - skillLevel) / 4 + 2);
    }

}
