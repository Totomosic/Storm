#pragma once
#include <atomic>
#include <deque>
#include <functional>

#include "EvalConstants.h"
#include "Evaluation.h"
#include "Format.h"
#include "MoveSelection.h"
#include "SearchConstants.h"
#include "SearchData.h"
#include "TimeManager.h"
#include "TranspositionTable.h"

#ifdef SWIG
#define STORM_API
#define ValueType int16_t
#endif

namespace Storm
{

    constexpr ValueType GetValueForTT(ValueType value, int ply)
    {
        return IsMateScore(value) ? (value < 0 ? value - ply : value + ply) : value;
    }

    constexpr ValueType GetValueFromTT(ValueType value, int ply)
    {
        return IsMateScore(value) ? (value < 0 ? value + ply : value - ply) : value;
    }

    constexpr EntryBound GetFullSearchBound(bool principalVariation, ValueType value, ValueType alpha, ValueType beta)
    {
        if (value >= beta)
            return BOUND_LOWER;
        if (principalVariation && value > alpha)
            return BOUND_EXACT;
        return BOUND_UPPER;
    }

    struct STORM_API SearchSettings
    {
    public:
        static constexpr int MaxMultiPv = 100;
        int MultiPv = 1;
        int SkillLevel = 20;
        int Threads = 1;
        size_t HashBytes = 0;
    };

    struct STORM_API SearchResult
    {
    public:
        std::vector<Move> PV;
        ValueType Score;
        Move BestMove;
        int PVIndex;
        int Depth;
        int SelDepth;
        // Nominal full-search path including its horizon edge, before the
        // quiescence continuations counted by the standard UCI seldepth.
        int FullSearchDepth = 0;
    };

    struct STORM_API BestMove
    {
    public:
        Storm::Move Move;
        Storm::Move PonderMove = MOVE_NONE;
    };

    class STORM_API Search
    {
    public:
        using SearchCallback = std::function<void(const SearchResult&)>;

    private:
        friend struct TerminalSearchTestAccess;

        struct STORM_API Thread
        {
        public:
            static constexpr int StackOffset = 4;
            // The root through the terminal horizon occupy MAX_PLY + 1
            // frames. An expanding node also clears killers two ahead.
            static constexpr int StackSize = StackOffset + MAX_PLY + 2;
            static_assert(StackOffset + (MAX_PLY - 1) + 2 < StackSize);
        public:
            bool Initialized = false;
            SearchStack Stack[StackSize];
            Move PvBuffer[MAX_PLY + 1];
            std::unique_ptr<ZobristHash[]> PositionHistory = nullptr;
            std::atomic_size_t Nodes{0};
            int Depth = 0;
            int SelDepth = 0;
            int FullSearchDepth = 0;
            int PvIndex = 0;
            int BestMoveChanges = 0;
            int ThreadIndex = 0;
            std::vector<RootMove> RootMoves;
            SearchTables Tables;
            Storm::Position Position;

        public:
            inline bool IsMain() const
            {
                return ThreadIndex == 0;
            }
        };

    private:
        TimeManager m_TimeManager;
        TranspositionTable m_TranspositionTable;
        SearchLimits m_Limits;
        SearchSettings m_Settings;
        std::vector<ZobristHash> m_PositionHistory;
        std::atomic_bool m_ShouldStop;
        std::atomic_bool m_Stopped;
        std::atomic_size_t m_LimitedNodes{0};
        const std::atomic_bool* m_Cancelled = nullptr;
        bool m_EnableLogging;
        std::deque<Thread> m_Threads;

    public:
        Search();

        inline TranspositionTable& GetTranspositionTable()
        {
            return m_TranspositionTable;
        }

        inline const SearchSettings& GetSettings() const
        {
            return m_Settings;
        }

        inline void SetLogging(bool enabled)
        {
            m_EnableLogging = enabled;
        }

        inline void SetSettings(const SearchSettings& settings)
        {
            m_Settings = settings;
        }

        // Record positions before each played move; the search adds its own root position.
        // Supply position.GetRepetitionHash() before applying a played move.
        void PushPosition(const ZobristHash& hash);
        void PopPosition();
        void ClearPositionHistory();
        void Ponder(const Position& position, SearchLimits limits, const SearchCallback& callback = {});
        BestMove SearchBestMove(const Position& position, SearchLimits limits, const SearchCallback& callback = {});
#ifndef SWIG
        // The caller owns this flag and may set it before the worker enters the search.
        BestMove SearchBestMoveCancellable(const Position& position,
          SearchLimits limits,
          const std::atomic_bool& cancelled,
          const SearchCallback& callback = {});
#endif
        size_t Perft(const Position& position, int depth);

        void Reset();

        void Stop();

    private:
        BestMove SearchPosition(const Position& position,
          SearchLimits limits,
          const std::atomic_bool* cancelled,
          const SearchCallback& callback);
        bool TryVisitNode(Thread* thread);
        size_t PerftPosition(Position& position, int depth);
        BestMove BeginSearch(Position& position, int depth, const SearchCallback& callback);
        void IterativeDeepeningSearch(Thread* thread, int maxDepth, const SearchCallback& callback);
        ValueType AspirationWindowSearch(Thread* thread, SearchStack* stack, const SearchCallback& callback);
        template<bool IsPvNode>
        ValueType AlphaBetaSearch(
          Thread* thread, SearchStack* stack, int depth, ValueType alpha, ValueType beta, bool cutNode);
        template<bool IsPvNode>
        ValueType QuiescenceSearch(
          Thread* thread, SearchStack* stack, int depth, ValueType alpha, ValueType beta, bool cutNode);

        void UpdateQuietStats(Thread* thread, SearchStack* stack, Move move) const;
        bool IsDraw(const Position& position, SearchStack* stack) const;
        bool ShouldStopSearch(Thread* thread) const;
        std::vector<RootMove> GenerateRootMoves(const Position& position, const std::unordered_set<Move>& only) const;
        int SelectBestMoveIndex(Thread* thread, int multipv, int skillLevel) const;
        void InitTimeManagement(const Position& position);
        void CreateAndInitializeThreads(Position& position, int count);
        void InitializeThread(Position& position, Thread* thread, int index);

        inline size_t GetTotalNodes() const
        {
            if (m_Limits.Nodes > 0 && !m_Limits.Infinite)
                return m_LimitedNodes.load(std::memory_order_relaxed);
            size_t count = 0;
            for (const Thread& thread : m_Threads)
            {
                count += thread.Nodes.load(std::memory_order_relaxed);
            }
            return count;
        }
    };

    void InitSearch();
}
