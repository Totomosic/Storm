#include "SearchThread.h"
#include "UciOutput.h"
#include <random>
#include <thread>

namespace Storm
{

    int LmrReductions[MAX_PLY + 1][MAX_MOVES + 1];

    template<typename T, size_t Width, size_t Height>
    void ClearTable(T table[Width][Height], T value)
    {
        for (size_t i = 0; i < Width; i++)
        {
            for (size_t j = 0; j < Height; j++)
                table[i][j] = value;
        }
    }

    template<typename T, size_t Width, size_t Height, size_t Depth>
    void ClearTable(T table[Width][Height][Depth], T value)
    {
        for (size_t i = 0; i < Width; i++)
        {
            for (size_t j = 0; j < Height; j++)
            {
                for (size_t k = 0; k < Depth; k++)
                    table[i][j][k] = value;
            }
        }
    }

    void InitSearch()
    {
        for (int depth = 1; depth <= MAX_PLY; depth++)
        {
            for (int index = 1; index <= MAX_MOVES; index++)
            {
                LmrReductions[depth][index] = int(std::round(1.0 + std::log(depth) + std::log(index) * 0.5));
            }
        }
    }

    void UpdatePV(Move* pv, Move move, Move* childPv)
    {
        for (*pv++ = move; childPv && *childPv != MOVE_NONE;)
            *pv++ = *childPv++;
        *pv = MOVE_NONE;
    }

    Search::Search()
        : m_TimeManager(),
          m_TranspositionTable(),
          m_Limits(),
          m_ShouldStop(false),
          m_Stopped(false),
          m_EnableLogging(true),
          m_Threads()
    {
    }

    void Search::PushPosition(const ZobristHash& hash)
    {
        m_PositionHistory.push_back(hash);
    }

    void Search::PopPosition()
    {
        if (!m_PositionHistory.empty())
            m_PositionHistory.pop_back();
    }

    void Search::Reset()
    {
        m_TranspositionTable.Clear();
        // ucinewgame must not carry learned move ordering from a different game.
        // Clear existing tables now, rather than spending the next move's clock.
        for (auto& thread : m_Threads)
        {
            ClearTable<Move, SQUARE_MAX, SQUARE_MAX>(thread.Tables.CounterMoves, MOVE_NONE);
            ClearTable<int16_t, COLOR_MAX, SQUARE_MAX, SQUARE_MAX>(thread.Tables.History, 0);
            ClearTable<int16_t, P_LIMIT, SQUARE_MAX, P_LIMIT * SQUARE_MAX>(thread.Tables.CounterMoveHistory, 0);
        }
    }

    void Search::ClearPositionHistory()
    {
        m_PositionHistory.clear();
    }

    void Search::Ponder(
      const Position& position, SearchLimits limits, const std::function<void(const SearchResult&)>& callback)
    {
        limits.Infinite = true;
        SearchBestMove(position, limits, callback);
    }

    BestMove Search::SearchBestMove(
      const Position& position, SearchLimits limits, const std::function<void(const SearchResult&)>& callback)
    {
        return SearchPosition(position, limits, nullptr, callback);
    }

    BestMove Search::SearchBestMoveCancellable(const Position& position,
      SearchLimits limits,
      const std::atomic_bool& cancelled,
      const SearchCallback& callback)
    {
        return SearchPosition(position, limits, &cancelled, callback);
    }

    BestMove Search::SearchPosition(const Position& position,
      SearchLimits limits,
      const std::atomic_bool* cancelled,
      const SearchCallback& callback)
    {
        m_Cancelled = cancelled;

        Position pos = position;
        m_Limits = limits;
        const int maximumDepth = limits.Depth > 0 && !limits.Infinite ? std::min(limits.Depth, MAX_PLY) : MAX_PLY;
        auto result = BeginSearch(pos, maximumDepth, callback);
        m_Cancelled = nullptr;
        if (m_EnableLogging && !limits.Infinite &&
            (limits.Nodes > 0 || limits.Milliseconds >= 0 || limits.WhiteTime >= 0 || limits.BlackTime >= 0))
        {
            // The final iteration can be incomplete. Report one matched work/time sample
            // after all search threads have stopped, without replacing the last completed PV.
            const auto nodes = GetTotalNodes();
            const auto elapsed = m_TimeManager.TotalElapsedMs();
            const auto nps = elapsed ? uint64_t(nodes) * 1000 / elapsed : 0;
            std::lock_guard<std::mutex> lock(UciOutputMutex);
            std::cout << "info nodes " << nodes << " time " << elapsed << " nps " << nps << std::endl;
        }
        return result;
    }

    size_t Search::Perft(const Position& pos, int depth)
    {
        Position position = pos;
        UndoInfo undo;
        size_t total = 0;
        Move moves[MAX_MOVES];
        MoveList moveList(moves);
        moveList.FillLegal<ALL>(position);

        auto startTime = std::chrono::high_resolution_clock::now();

        for (Move move : moveList)
        {
            position.ApplyMove(move, &undo);
            size_t perft = PerftPosition(position, depth - 1);
            position.UndoMove(move, undo);

            total += perft;

            if (m_EnableLogging)
                std::cout << UCI::FormatMove(move) << ": " << perft << std::endl;
        }
        if (m_EnableLogging)
        {
            auto endTime = std::chrono::high_resolution_clock::now();
            auto elapsed = endTime - startTime;
            std::cout << "====================================" << std::endl;
            std::cout << "Total Time: " << std::chrono::duration_cast<std::chrono::milliseconds>(elapsed).count()
                      << "ms" << std::endl;
            std::cout << "Total Nodes: " << total << std::endl;
            std::cout << "Nodes per Second: "
                      << (size_t)(total /
                                  (double)std::chrono::duration_cast<std::chrono::nanoseconds>(elapsed).count() * 1e9)
                      << std::endl;
        }
        return total;
    }

    void Search::Stop()
    {
        m_ShouldStop = true;
    }

    size_t Search::PerftPosition(Position& position, int depth)
    {
        if (depth <= 0)
            return 1;

        Move moves[MAX_MOVES];
        Move* it = moves;
        Move* end;
        if (position.ColorToMove == COLOR_WHITE)
            end = GenerateAllLegal<COLOR_WHITE, ALL>(position, moves);
        else
            end = GenerateAllLegal<COLOR_BLACK, ALL>(position, moves);
        UndoInfo undo;
        if (depth == 1)
        {
            return end - it;
        }
        size_t nodes = 0;
        while (it != end)
        {
            Move move = *it++;
            position.ApplyMove(move, &undo);
            nodes += PerftPosition(position, depth - 1);
            position.UndoMove(move, undo);
        }
        return nodes;
    }

    BestMove Search::BeginSearch(Position& position, int depth, const SearchCallback& callback)
    {
        m_Stopped = false;
        m_ShouldStop = false;
        m_LimitedNodes.store(0, std::memory_order_relaxed);

        if (m_Settings.HashBytes > 0 && !m_TranspositionTable.IsSameSize(m_Settings.HashBytes))
            m_TranspositionTable.SetSize(m_Settings.HashBytes);

        InitTimeManagement(position);
        CreateAndInitializeThreads(position, m_Settings.Threads);
        if (m_Threads[0].RootMoves.empty())
            return {MOVE_NONE, MOVE_NONE};

        std::vector<std::thread> threads;
        for (int i = 1; i < m_Threads.size(); i++)
        {
            threads.push_back(std::thread(std::bind(&Search::IterativeDeepeningSearch,
                                            std::placeholders::_1,
                                            std::placeholders::_2,
                                            std::placeholders::_3,
                                            std::placeholders::_4),
              this,
              &m_Threads[i],
              depth,
              callback));
        }

        IterativeDeepeningSearch(&m_Threads[0], depth, callback);

        for (std::thread& thread : threads)
            thread.join();

        Move bestMove = MOVE_NONE;
        Move ponderMove = MOVE_NONE;
        Thread& mainThread = m_Threads[0];
        if (mainThread.RootMoves.size() >= 1)
        {
            int bestIndex = SelectBestMoveIndex(&mainThread, mainThread.RootMoves.size(), m_Settings.SkillLevel);
            bestMove = mainThread.RootMoves[bestIndex].Pv[0];
            if (mainThread.RootMoves[bestIndex].Pv.size() > 1)
                ponderMove = mainThread.RootMoves[bestIndex].Pv[1];
        }
        return {bestMove, ponderMove};
    }

    static void ReportRootMove(const RootMove& bestMove, int pvIndex, int depth, int selDepth, bool upperBound,
      bool lowerBound, size_t nodes, size_t elapsed, size_t hashfull, bool m_EnableLogging,
      const Search::SearchCallback& callback)
    {
        if (m_EnableLogging)
        {
            std::lock_guard<std::mutex> lock(UciOutputMutex);
            std::cout << "info depth " << depth << " seldepth " << selDepth << " score ";
            if (!IsMateScore(bestMove.Score))
            {
                std::cout << "cp " << bestMove.Score;
            }
            else
            {
                if (bestMove.Score > 0)
                    std::cout << "mate " << (GetPliesFromMateScore(bestMove.Score) / 2 + 1);
                else
                    std::cout << "mate " << -(GetPliesFromMateScore(bestMove.Score) / 2);
            }
            if (upperBound)
                std::cout << " upperbound";
            else if (lowerBound)
                std::cout << " lowerbound";
            std::cout << " nodes " << nodes << " nps "
                      << size_t(nodes * 1000 / (elapsed + 1));
            std::cout << " time " << elapsed << " hashfull "
                      << hashfull << " multipv " << pvIndex + 1;
            std::cout << " pv";
            for (Move mv : bestMove.Pv)
                std::cout << " " << UCI::FormatMove(mv);
            std::cout << std::endl;
        }
        if (callback)
        {
            SearchResult result;
            result.BestMove = bestMove.Pv[0];
            result.Depth = depth;
            result.SelDepth = selDepth;
            result.FullSearchDepth = bestMove.FullSearchDepth;
            result.PVIndex = pvIndex;
            result.Score = bestMove.Score;
            result.PV = bestMove.Pv;
            callback(result);
        }
    }

    void Search::IterativeDeepeningSearch(Thread* thread, int maxDepth, const SearchCallback& callback)
    {
        SearchStack* stack = thread->Stack + Thread::StackOffset;

        const int maxLines = std::min(SearchSettings::MaxMultiPv, (int)thread->RootMoves.size());
        const int multipv = std::min(std::max(m_Settings.MultiPv, GetMultiPv(m_Settings.SkillLevel)), maxLines);

        // MultiPV positions are not ranked until every requested line at this
        // depth has been searched. Keep the last completed ranking on stop.
        const bool coherentMultiPv = m_Settings.MultiPv > 1 && multipv > 1;
        std::vector<RootMove> completedRootMoves;
        int depthSinceMoveChange = 0;
        float evalAverage = 0;

        while (thread->Depth <= maxDepth)
        {
            if (thread->IsMain())
                m_TimeManager.StartNewDepth();
            thread->BestMoveChanges /= 2;
            for (int i = 0; i < multipv; i++)
            {
                thread->PvIndex = i;
                thread->SelDepth = 0;
                thread->FullSearchDepth = 0;
                ValueType value = AspirationWindowSearch(thread, stack, callback);

                if (ShouldStopSearch(thread))
                    break;
            }

            if (ShouldStopSearch(thread))
            {
                if (coherentMultiPv && thread->IsMain() && !completedRootMoves.empty())
                    thread->RootMoves.swap(completedRootMoves);
                break;
            }

            for (RootMove& mv : thread->RootMoves)
                mv.PreviousScore = mv.Score;
            // Only the first multipv moves won a completed exact rank search.
            // The remaining suffix can retain a provisional bound from the
            // last rank's aspiration retries. Never promote one to an exact
            // published row (or select it as the completed best move).
            const auto rankedEnd = coherentMultiPv ? thread->RootMoves.begin() + multipv : thread->RootMoves.end();
            std::stable_sort(thread->RootMoves.begin(), rankedEnd);
            if (coherentMultiPv && thread->IsMain())
            {
                completedRootMoves = thread->RootMoves;
                for (int i = 0; i < std::min(multipv, m_Settings.MultiPv); i++)
                    ReportRootMove(thread->RootMoves[i], i, thread->RootMoves[i].SearchedDepth, thread->RootMoves[i].SelDepth,
                      false, false, GetTotalNodes(), m_TimeManager.TotalElapsedMs(), m_TranspositionTable.HashFull(),
                      m_EnableLogging, callback);
            }

            // If playing a match, break if only one legal move
            if (thread->RootMoves.size() == 1 && (m_Limits.WhiteTime > 0 || m_Limits.BlackTime > 0))
                break;

            if (thread->IsMain() && !m_Limits.Infinite && m_Limits.Milliseconds < 0 &&
                (m_Limits.WhiteTime >= 0 || m_Limits.BlackTime >= 0))
            {
                int64_t depthTime = m_TimeManager.ElapsedMs();
                if (m_TimeManager.RemainingAllocatedTime() < depthTime)
                    break;

                evalAverage += (thread->RootMoves[0].Score - evalAverage) * (thread->Depth < 8 ? 1.0f : 0.1f);

                if (thread->BestMoveChanges == 0)
                    depthSinceMoveChange++;
                else
                    depthSinceMoveChange = 0;

                double extension = 1.0 + std::max(0.0, (evalAverage - thread->RootMoves[0].Score) / 70.0);
                double instability = 1.0 + std::max(1.0, 2.0 - 10.0 / thread->Depth) * thread->BestMoveChanges;
                double reduction = 1.0 - std::min(0.75, depthSinceMoveChange * depthSinceMoveChange / 1400.0);
                double multiplier = instability * reduction * extension;
                if (m_TimeManager.GetMaxTime() < 60000)
                    multiplier = std::min(multiplier, 1.0);
                m_TimeManager.SetAllocatedTimeMultiplier(multiplier);
            }

            thread->Depth++;
        }
    }

    ValueType Search::AspirationWindowSearch(Thread* thread, SearchStack* stack, const SearchCallback& callback)
    {
        bool isMainThread = thread->ThreadIndex == 0;
        const bool coherentMultiPv = m_Settings.MultiPv > 1 && thread->RootMoves.size() > 1;
        int depth = thread->Depth;
        // Each rank is selected from the remaining root moves, so its own
        // previous score is the useful initial aspiration estimate.
        const bool secondary = coherentMultiPv && thread->PvIndex > 0;
        ValueType value = thread->RootMoves[secondary ? thread->PvIndex : 0].PreviousScore;
        ValueType delta = 0;
        ValueType alpha = -VALUE_MATE;
        ValueType beta = VALUE_MATE;
        if (depth >= AspirationWindowDepth && (!secondary || value > -VALUE_MATE))
        {
            delta = InitialAspirationWindow;
            alpha = std::max<ValueType>(value - delta, -VALUE_MATE);
            beta = std::min<ValueType>(value + delta, VALUE_MATE);
        }

        int betaCutoffs = 0;
        while (true)
        {
            // Complete ranked MultiPV cohorts must compare values at the
            // same actual root depth, including after a fail-high retry.
            int adjustedDepth = coherentMultiPv ? depth : std::max(1, depth - betaCutoffs);
            stack->ExtensionsLeft = GetSearchExtensionBudget(adjustedDepth);
            value = AlphaBetaSearch<true>(thread, stack, adjustedDepth, alpha, beta, false);

            std::stable_sort(thread->RootMoves.begin() + thread->PvIndex, thread->RootMoves.end());

            if (ShouldStopSearch(thread))
                break;

            RootMove& best = thread->RootMoves[thread->PvIndex];
            best.SelDepth = std::max(thread->FullSearchDepth, thread->SelDepth);
            best.FullSearchDepth = thread->FullSearchDepth;
            best.SearchedDepth = adjustedDepth;
            if (!coherentMultiPv && isMainThread && ((value > alpha && value < beta) || m_TimeManager.TotalElapsedMs() > 3000) &&
                thread->PvIndex < m_Settings.MultiPv)
            {
                ReportRootMove(best, thread->PvIndex, depth, best.SelDepth,
                  best.Score <= alpha, best.Score >= beta, GetTotalNodes(), m_TimeManager.TotalElapsedMs(),
                  m_TranspositionTable.HashFull(), m_EnableLogging, callback);
            }

            if (value <= alpha && value != -VALUE_MATE)
            {
                beta = (alpha + beta) / 2;
                alpha = std::max<ValueType>(value - delta, -VALUE_MATE);
                betaCutoffs = 0;
            }
            else if (value >= beta && value != VALUE_MATE)
            {
                beta = std::min<ValueType>(value + delta, VALUE_MATE);
                betaCutoffs++;
            }
            else
                break;
            delta += delta * 2 / 3;
        }

        return value;
    }

    template<bool IsPvNode>
    ValueType Search::AlphaBetaSearch(
      Thread* thread, SearchStack* stack, int depth, ValueType alpha, ValueType beta, bool cutNode)
    {
        if (ShouldStopSearch(thread))
            return VALUE_NONE;

        constexpr int FirstMoveIndex = 1;
        Position& position = thread->Position;
        const bool IsRoot = IsPvNode && stack->Ply == 0;
        STORM_ASSERT(IsPvNode || alpha == beta - 1, "Invalid alpha beta bounds");
        STORM_ASSERT(alpha < beta, "Invalid alpha beta bounds");
        STORM_ASSERT(!(IsPvNode && cutNode), "Invalid configuration");

        // This separate diagnostic preserves the extension-budget invariant:
        // quiescence can legally search beyond the full-search horizon.
        thread->FullSearchDepth = std::max(thread->FullSearchDepth, stack->Ply);
        if (depth <= 0)
            return QuiescenceSearch<IsPvNode>(thread, stack, depth, alpha, beta, cutNode);

        // Overlap the table read with draw checks and search-stack preparation.
        // Excluded-move nodes must retain their distinct identity.
        ZobristHash ttHash = position.GetTranspositionHash();
        if (stack->SkipMove != MOVE_NONE)
            ttHash ^= uint64_t(stack->SkipMove) << 32;
        m_TranspositionTable.Prefetch(ttHash);
        stack->PositionHistory[0] = position.GetRepetitionHash();
        if (!IsRoot && IsDraw(position, stack))
            return VALUE_DRAW;

        // The horizon is a leaf. Decide it before preparing any deeper frame.
        if (stack->Ply >= MAX_PLY)
            return Evaluate(position);

        const bool inCheck = position.InCheck();

        Move pv[MAX_PLY];
        Move quietMoves[MAX_MOVES];
        int quietMoveCount = 0;
        UndoInfo undo;
        int16_t* cmhPtr[MaxCmhPly];

        (stack + 1)->Ply = stack->Ply + 1;
        (stack + 1)->LastNullPly = stack->LastNullPly;
        pv[0] = MOVE_NONE;
        (stack + 1)->PV = pv;
        (stack + 1)->StaticEvaluation = VALUE_NONE;
        (stack + 1)->PositionHistory = stack->PositionHistory + 1;
        (stack + 1)->SkipMove = MOVE_NONE;
        (stack + 2)->Killers[0] = (stack + 2)->Killers[1] = MOVE_NONE;

        // Mate distance pruning
        if (!IsRoot)
        {
            alpha = std::max(MatedIn(stack->Ply), alpha);
            beta = std::min(MateIn(stack->Ply), beta);
            if (alpha >= beta)
                return alpha;
        }

        const ValueType originalAlpha = alpha;
        SetCounterMoveHistoryPointer(cmhPtr, stack, &thread->Tables.CounterMoveHistory, stack->Ply);

        Move previousMove = (stack - 1)->CurrentMove;
        Move move;

        bool ttHit = false;
        TranspositionTableEntry* ttEntry = m_TranspositionTable.GetEntry(ttHash, ttHit);

        ValueType ttValue = IsRoot ? thread->RootMoves[thread->PvIndex].Score :
                            ttHit  ? GetValueFromTT(ttEntry->GetValue(), stack->Ply) :
                                     VALUE_NONE;
        Move ttMove = IsRoot ? thread->RootMoves[thread->PvIndex].Pv[0] : ttHit ? ttEntry->GetMove() : MOVE_NONE;

        if (!IsPvNode && ttHit && ttEntry->GetDepth() >= depth)
        {
            EntryBound bound = ttEntry->GetBound();
            STORM_ASSERT(ttEntry->GetMove() != MOVE_NONE || bound == BOUND_UPPER, "Invalid Entry");
            if ((bound == BOUND_LOWER && ttValue >= beta) || (bound == BOUND_UPPER && ttValue <= alpha) ||
                bound == BOUND_EXACT)
            {
                if (!position.IsCapture(ttMove))
                {
                    if (bound == BOUND_LOWER)
                    {
                        UpdateQuietStats(thread, stack, ttMove);
                        AddToHistory(position, stack, cmhPtr, &thread->Tables, ttMove, GetHistoryValue(depth));
                    }
                    else if (bound == BOUND_UPPER)
                        AddToHistory(position, stack, cmhPtr, &thread->Tables, ttMove, -GetHistoryValue(depth));
                }
                return ttValue;
            }
        }

        // Static evaluation
        if (!inCheck)
        {
            if (ttHit)
                stack->StaticEvaluation = ttEntry->GetStaticEvaluation();
            else if ((stack - 1)->CurrentMove == MOVE_NONE && (stack - 1)->StaticEvaluation > VALUE_NONE)
                stack->StaticEvaluation = -(stack - 1)->StaticEvaluation;
            else
                stack->StaticEvaluation = Evaluate(position);
        }

        const bool improving = !inCheck ? stack->StaticEvaluation >= (stack - 2)->StaticEvaluation : false;

        if (!IsPvNode && !inCheck && (stack - 1)->CurrentMove != MOVE_NONE && !IsMateScore(beta))
        {
            // Razoring
            if (depth <= RazorDepth && stack->SkipMove == MOVE_NONE && stack->StaticEvaluation + RazorMargin < beta)
            {
                ValueType value = QuiescenceSearch<false>(thread, stack, 0, alpha, beta, cutNode);
                if (value < beta)
                    return value;
            }

            // Static reverse futility cannot prove that a legal move other
            // than the singular candidate really reaches the verification bound.
            if (stack->SkipMove == MOVE_NONE && position.GetNonPawnMaterial() > 0 && depth <= FutilityDepth &&
                stack->StaticEvaluation - GetFutilityMargin(depth) >= beta)
            {
                // A static cutoff must not turn a terminal draw into a score.
                return HasLegalMoveNotInCheck(position) ? stack->StaticEvaluation : VALUE_DRAW;
            }

            // Null move pruning
            if (depth >= NullMoveDepth && (stack - 1)->CurrentMove != MOVE_NONE && stack->SkipMove == MOVE_NONE &&
                // One real move from the rule-50 boundary, a speculative pass
                // may suppress a forced pawn push or capture that resets the clock.
                position.HalfTurnsSinceCaptureOrPush < 99 && stack->StaticEvaluation >= beta &&
                position.GetNonPawnMaterial() >= 2 * RookValueEg &&
                !IsMateScore(stack->StaticEvaluation))
            {
                // Passing the turn assumes the side to move has a legal move.
                if (!HasLegalMoveNotInCheck(position))
                    return VALUE_DRAW;
                if (!TryVisitNode(thread))
                    return VALUE_NONE;
                UndoInfo undo;
                position.ApplyNullMove(&undo);

                (stack + 1)->PreviousArrival = COLOR_PIECE_NONE;
                (stack + 1)->LastNullPly = stack->Ply + 1;
                (stack + 1)->ExtensionsLeft = stack->ExtensionsLeft;
                stack->CurrentMove = MOVE_NONE;
                stack->MoveCount = FirstMoveIndex;

                ValueType value = -AlphaBetaSearch<false>(thread,
                  stack + 1,
                  depth - GetNullMoveDepthReduction(depth, stack->StaticEvaluation, beta),
                  -beta,
                  -beta + 1,
                  true);
                position.UndoNullMove(undo);
                (stack + 1)->LastNullPly = stack->LastNullPly;
                if (value >= beta)
                    return IsMateScore(value) ? beta : value;
            }

            // ProbCut
            if (depth >= ProbCutDepth)
            {
                ValueType probCutBeta = GetProbCutBeta(beta, improving);
                MoveSelector<PROBCUT_CAPTURES> selector(position);

                UndoInfo undo;

                while ((move = selector.GetNextMove()) != MOVE_NONE)
                {
                    if (move != stack->SkipMove && position.IsLegal(move))
                    {
                        if (!TryVisitNode(thread))
                            return VALUE_NONE;
                        stack->CurrentMove = move;
                        position.ApplyMove(move, &undo);
                        (stack + 1)->PreviousArrival = position.GetPieceOnSquare(GetToSquare(move));
                        (stack + 1)->ExtensionsLeft = stack->ExtensionsLeft;
                        ValueType value =
                          -QuiescenceSearch<false>(thread, stack + 1, 0, -probCutBeta, -probCutBeta + 1, !cutNode);
                        if (value >= probCutBeta)
                        {
                            value = -AlphaBetaSearch<false>(
                              thread, stack + 1, depth - ProbCutDepth + 1, -probCutBeta, -probCutBeta + 1, !cutNode);
                        }

                        position.UndoMove(move, undo);

                        if (value >= probCutBeta)
                        {
                            return value;
                        }
                    }
                }
            }
        }

        Move counterMove = thread->Tables.CounterMoves[GetFromSquare(previousMove)][GetToSquare(previousMove)];
        MoveSelector<ALL_MOVES> selector(position, stack, ttMove, counterMove, stack->Killers, &thread->Tables);

        ValueType bestValue = -VALUE_MATE;
        Move bestMove = MOVE_NONE;
        int moveIndex = 0;

        while ((move = selector.GetNextMove()) != MOVE_NONE)
        {
            if (IsRoot && std::find(thread->RootMoves.begin() + thread->PvIndex, thread->RootMoves.end(), move) ==
                            thread->RootMoves.end())
                continue;

            if (move == stack->SkipMove)
                continue;

            if (thread->IsMain() && IsRoot && m_TimeManager.TotalElapsedMs() > 3000 && m_EnableLogging)
            {
                std::lock_guard<std::mutex> lock(UciOutputMutex);
                std::cout << "info depth " << depth << " currmove " << UCI::FormatMove(move) << " currmovenumber "
                          << moveIndex + 1 << std::endl;
            }

            const bool givesCheck = position.GivesCheck(move);
            const bool isCapture = position.IsCapture(move);
            const bool isPromotion = GetMoveType(move) == PROMOTION;
            const bool isCaptureOrPromotion = isCapture || isPromotion;

            // At shallow non-PV nodes, spend the remaining budget on promising
            // moves instead of the long tail of quiets. Keep tactical moves,
            // evasions and pawn-only zugzwangs out of this pruning rule.
            if (!IsPvNode && !inCheck && depth <= 5 && !isCaptureOrPromotion && !givesCheck &&
                !IsMateScore(bestValue) && position.GetNonPawnMaterial(position.ColorToMove) > 0 &&
                moveIndex >= (3 + depth * depth) / (improving ? 1 : 2) &&
                move != stack->Killers[0] && move != stack->Killers[1])
                continue;

            // Shallow depth pruning
            if (!IsRoot && position.GetNonPawnMaterial(position.ColorToMove) > 0 && !IsMateScore(bestValue))
            {
                if (!isCaptureOrPromotion && !givesCheck)
                {
                    if (!position.SeeGE(move, -15 * (depth - 1) * (depth - 1)))
                        continue;
                }
                else if (!position.SeeGE(move, -PawnValueMg * depth))
                    continue;
            }

            // CMH Pruning
            if (!IsRoot && moveIndex > FirstMoveIndex && depth <= CmhPruneDepth)
            {
                int piecePosition = position.GetPieceOnSquare(GetFromSquare(move)) * SQUARE_MAX + GetToSquare(move);
                if ((cmhPtr[0] == nullptr || cmhPtr[0][piecePosition] < 0) &&
                    (cmhPtr[1] == nullptr || cmhPtr[1][piecePosition] < 0))
                    continue;
            }

            if (!IsRoot && !position.IsLegal(move))
                continue;

            ++moveIndex;
            stack->MoveCount = moveIndex;

            int newDepth = depth - 1;
            int depthExtension = 0;

            // Each extension must earn its way onto the path. Extending both
            // checks and routine evasions can otherwise use up the clock at low depth.
            const bool firstPvMove = IsPvNode && moveIndex == FirstMoveIndex;
            const bool hasExtensionBudget = stack->ExtensionsLeft > 0;
            // Singular extension: a separate search verifies the alternatives.
            if (hasExtensionBudget && !IsRoot && depth >= SingularExtensionDepth && stack->SkipMove == MOVE_NONE && move == ttMove && ttHit &&
                !IsMateScore(ttValue) && ttEntry->GetBound() == BOUND_LOWER &&
                ttEntry->GetDepth() >= depth - SingularDepthTolerance)
            {
                ValueType singularBeta = GetSingularBeta(ttValue, depth);
                stack->SkipMove = move;
                ValueType score = AlphaBetaSearch<false>(
                  thread, stack, GetSingularDepth(depth), singularBeta - 1, singularBeta, cutNode);
                stack->SkipMove = MOVE_NONE;
                if (score < singularBeta)
                    depthExtension = 1;
            }
            else if (hasExtensionBudget && givesCheck && (firstPvMove || (ttHit && move == ttMove)) &&
                     position.SeeGE(move))
                depthExtension = 1;
            else if (hasExtensionBudget && !inCheck && firstPvMove && depth >= 4 && !isCaptureOrPromotion &&
                     GetMoveType(move) != CASTLE)
            {
                // Only a leading PV candidate with two strong history signals.
                int piecePosition = position.GetPieceOnSquare(GetFromSquare(move)) * SQUARE_MAX + GetToSquare(move);
                if (cmhPtr[0] != nullptr && cmhPtr[1] != nullptr && cmhPtr[0][piecePosition] >= 3 * MAX_HISTORY_SCORE / 4 &&
                    cmhPtr[1][piecePosition] >= 3 * MAX_HISTORY_SCORE / 4)
                {
                    depthExtension = 1;
                }
            }

            newDepth += depthExtension;

            const bool tryLmr = depth >= LmrDepth && moveIndex >= LmrMoveIndex + 2 * IsRoot &&
                (!isCaptureOrPromotion || cutNode) && !depthExtension;
            // The history lookup needs the moving piece before ApplyMove.
            const ValueType lmrHistory = tryLmr ? GetHistoryScore(stack, position, cmhPtr, move, &thread->Tables) : 0;

            size_t preHash = position.Hash.Hash;

            if (!TryVisitNode(thread))
                return VALUE_NONE;
            position.ApplyMove(move, &undo, givesCheck);
            (stack + 1)->PreviousArrival = position.GetPieceOnSquare(GetToSquare(move));
            (stack + 1)->ExtensionsLeft = stack->ExtensionsLeft - depthExtension;

            size_t postHash = position.Hash.Hash;

            stack->CurrentMove = move;

            ValueType value;
            bool fullDepthSearch = false;

            if (tryLmr)
            {
                int reduction = GetLmrReduction<IsPvNode>(improving, depth, moveIndex);
                if ((stack - 1)->MoveCount > 13)
                    reduction--;

                if (cutNode && move != stack->Killers[0])
                    reduction += 2;

                reduction -=
                  2 * lmrHistory / MAX_HISTORY_SCORE;

                int lmrDepth = std::clamp(newDepth - reduction, 1, newDepth);
                value = -AlphaBetaSearch<false>(thread, stack + 1, lmrDepth, -(alpha + 1), -alpha, true);
                STORM_ASSERT(position.Hash.Hash == postHash, "Invalid");
                fullDepthSearch = value > alpha && lmrDepth != newDepth;
            }
            else
            {
                fullDepthSearch = !IsPvNode || moveIndex > FirstMoveIndex;
            }

            if (fullDepthSearch)
            {
                value = -AlphaBetaSearch<false>(thread, stack + 1, newDepth, -(alpha + 1), -alpha, !cutNode);
                STORM_ASSERT(position.Hash.Hash == postHash, "Invalid");
            }
            if (IsPvNode && (moveIndex == FirstMoveIndex || (value > alpha && (IsRoot || value < beta))))
            {
                pv[0] = MOVE_NONE;
                (stack + 1)->PV = pv;

                value = -AlphaBetaSearch<true>(thread, stack + 1, newDepth, -beta, -alpha, false);
                STORM_ASSERT(position.Hash.Hash == postHash, "Invalid");
            }

            position.UndoMove(move, undo);
            STORM_ASSERT(
              position.Hash.Hash == preHash, "Invalid {} {}", GetFENFromPosition(position), UCI::FormatMove(move));

            if (ShouldStopSearch(thread))
            {
                m_Stopped = true;
                return VALUE_NONE;
            }

            if (IsRoot)
            {
                RootMove& rootMove = *std::find(thread->RootMoves.begin(), thread->RootMoves.end(), move);
                // A freshly considered move is provisional until it wins a
                // completed aspiration pass. Never retain an old exact depth.
                rootMove.SearchedDepth = 0;
                rootMove.SelDepth = 0;
                rootMove.FullSearchDepth = 0;
                if (moveIndex == FirstMoveIndex || (value > alpha))
                {
                    rootMove.Score = value;
                    rootMove.Pv.resize(1);
                    for (Move* m = (stack + 1)->PV; *m != MOVE_NONE; ++m)
                        rootMove.Pv.push_back(*m);
                    if (moveIndex > FirstMoveIndex)
                        thread->BestMoveChanges++;
                }
                else
                    rootMove.Score = -VALUE_MATE;
            }

            if (value > bestValue)
            {
                bestValue = value;
                bestMove = move;
                if (value > alpha)
                {

                    alpha = value;
                    if (IsPvNode)
                        UpdatePV(stack->PV, move, (stack + 1)->PV);

                    if (value >= beta)
                    {
                        if (!isCaptureOrPromotion)
                        {
                            int16_t historyScore = GetHistoryValue(depth);
                            UpdateQuietStats(thread, stack, move);
                            AddToHistory(position, stack, cmhPtr, &thread->Tables, move, historyScore);

                            for (int i = 0; i < quietMoveCount; i++)
                                AddToHistory(position, stack, cmhPtr, &thread->Tables, quietMoves[i], -historyScore);
                        }
                        break;
                    }
                }
            }

            if (!isCaptureOrPromotion)
                quietMoves[quietMoveCount++] = move;
        }

        if (bestValue == -VALUE_MATE)
        {
            if (stack->SkipMove != MOVE_NONE)
                return alpha;
            if (inCheck)
                return MatedIn(stack->Ply);
            return VALUE_DRAW;
        }

        // A later MultiPV pass excludes previous PVs. A root move filter
        // likewise searches only part of the position; neither may publish a
        // bound under the unrestricted position's transposition key.
        const bool restrictedRoot = IsRoot && (thread->PvIndex != 0 || !m_Limits.Only.empty());
        if (stack->SkipMove == MOVE_NONE && !restrictedRoot)
            ttEntry->Update(ttHash,
              bestMove,
              depth,
              GetFullSearchBound(IsPvNode, bestValue, originalAlpha, beta),
              GetValueForTT(bestValue, stack->Ply),
              stack->StaticEvaluation);
        return bestValue;
    }

    template<bool IsPvNode>
    ValueType Search::QuiescenceSearch(
      Thread* thread, SearchStack* stack, int depth, ValueType alpha, ValueType beta, bool cutNode)
    {
        STORM_ASSERT(alpha < beta, "Invalid bounds");
        STORM_ASSERT(stack->SkipMove == MOVE_NONE, "Invalid skip move");
        if (ShouldStopSearch(thread))
            return VALUE_NONE;
        Position& position = thread->Position;
        // Count every reached ply, including forcing captures, evasions,
        // draws and table hits below the nominal full-search horizon.
        thread->SelDepth = std::max(thread->SelDepth, stack->Ply);
        const bool inCheck = position.InCheck();

        ValueType futilityBase = -VALUE_MATE;

        Move pv[MAX_PLY];
        UndoInfo undo;

        alpha = std::max(alpha, MatedIn(stack->Ply));
        beta = std::min(beta, MateIn(stack->Ply));
        if (alpha >= beta)
            return alpha;

        depth = inCheck ? -1 : 0;

        const ZobristHash ttHash = position.GetTranspositionHash();
        m_TranspositionTable.Prefetch(ttHash);
        stack->PositionHistory[0] = position.GetRepetitionHash();

        if (IsDraw(position, stack))
            return VALUE_DRAW;

        // Stand-pat and TT cutoffs assume there's a legal move. A position
        // without one is a draw when the side to move isn't in check.
        if (!inCheck && !HasLegalMoveNotInCheck(position))
            return VALUE_DRAW;

        if (stack->Ply >= MAX_PLY)
            return Evaluate(position);

        bool ttHit;
        TranspositionTableEntry* ttEntry = m_TranspositionTable.GetEntry(ttHash, ttHit);
        Move ttMove = ttHit ? ttEntry->GetMove() : MOVE_NONE;
        ValueType ttValue = ttHit ? GetValueFromTT(ttEntry->GetValue(), stack->Ply) : VALUE_NONE;

        if (!IsPvNode && ttHit && ttEntry->GetDepth() >= depth && !IsMateScore(ttValue))
        {
            EntryBound bound = ttEntry->GetBound();
            if ((bound == BOUND_LOWER && ttValue >= beta) || (bound == BOUND_UPPER && ttValue <= alpha) ||
                (bound == BOUND_EXACT))
                return ttValue;
        }

        if (!inCheck)
        {
            if (ttHit)
                stack->StaticEvaluation = ttEntry->GetStaticEvaluation();
            else
                stack->StaticEvaluation = Evaluate(position);

            if (stack->StaticEvaluation >= beta)
                return stack->StaticEvaluation;
            if (alpha < stack->StaticEvaluation)
                alpha = stack->StaticEvaluation;

            futilityBase = stack->StaticEvaluation + 80;
        }
        else
        {
            stack->StaticEvaluation = MatedIn(stack->Ply);
        }

        (stack + 1)->Ply = stack->Ply + 1;
        (stack + 1)->LastNullPly = stack->LastNullPly;
        (stack + 1)->PV = pv;
        (stack + 1)->PositionHistory = stack->PositionHistory + 1;
        (stack + 1)->StaticEvaluation = VALUE_NONE;
        (stack + 1)->SkipMove = MOVE_NONE;

        MoveSelector<QUIESCENCE> selector(position);

        ValueType bestValue = stack->StaticEvaluation;
        Move bestMove = MOVE_NONE;
        int moveIndex = 0;

        Move move;

        while ((move = selector.GetNextMove()) != MOVE_NONE)
        {
            if (!position.IsLegal(move))
                continue;

            ++moveIndex;
            bool givesCheck = position.GivesCheck(move);

            if (bestValue > -VALUE_MATE && !givesCheck && !inCheck && futilityBase > -VALUE_MATE &&
                GetMoveType(move) != PROMOTION)
            {
                if (moveIndex > 2)
                    continue;
            }

            if (!TryVisitNode(thread))
                return VALUE_NONE;
            position.ApplyMove(move, &undo, givesCheck);
            stack->CurrentMove = move;
            pv[0] = MOVE_NONE;
            ValueType value = -QuiescenceSearch<IsPvNode>(thread, stack + 1, 0, -beta, -alpha, cutNode);
            position.UndoMove(move, undo);

            if (ShouldStopSearch(thread))
            {
                m_Stopped = true;
                return VALUE_NONE;
            }

            if (value > bestValue)
            {
                bestValue = value;
                if (value > alpha)
                {
                    bestMove = move;
                    alpha = value;
                    if (IsPvNode)
                        UpdatePV(stack->PV, move, (stack + 1)->PV);

                    if (value >= beta)
                        break;
                }
            }
        }

        if (inCheck && moveIndex == 0)
            return MatedIn(stack->Ply);

        ttEntry->Update(ttHash,
          bestMove,
          depth,
          bestValue >= beta ? BOUND_LOWER : ((IsPvNode && bestMove != MOVE_NONE) ? BOUND_EXACT : BOUND_UPPER),
          GetValueForTT(bestValue, stack->Ply),
          stack->StaticEvaluation);
        return bestValue;
    }

    void Search::UpdateQuietStats(Thread* thread, SearchStack* stack, Move move) const
    {
        if (move != stack->Killers[0])
        {
            stack->Killers[1] = stack->Killers[0];
            stack->Killers[0] = move;
        }
        if ((stack - 1)->CurrentMove != MOVE_NONE)
            thread->Tables
              .CounterMoves[GetFromSquare((stack - 1)->CurrentMove)][GetToSquare((stack - 1)->CurrentMove)] = move;
    }

    bool Search::IsDraw(const Position& position, SearchStack* stack) const
    {
        if (position.HalfTurnsSinceCaptureOrPush >= 100)
        {
            // Checkmate takes precedence over a draw; an in-check position may still have an evasion.
            if (!position.InCheck())
                return true;
            Move moves[MAX_MOVES];
            MoveList legal(moves);
            legal.FillLegal<ALL>(position);
            return legal.begin() != legal.end();
        }
        if (InsufficientMaterial(position))
            return true;

        size_t priorPositions = stack->Ply + m_PositionHistory.size();
        // A null move changes the side to play but is not a legal game move.
        // Its descendants cannot claim a repetition across the artificial pass.
        if (stack->LastNullPly >= 0)
            priorPositions = std::min(priorPositions, size_t(stack->Ply - stack->LastNullPly));
        // A repeat strictly inside the search tree is a cycle heuristic. A
        // single earlier occurrence in the played game is not a claim.
        int priorMatches = 0;
        for (int ply = 2; ply <= position.HalfTurnsSinceCaptureOrPush && size_t(ply) <= priorPositions; ply += 2)
        {
            if (stack->PositionHistory[-ply] == stack->PositionHistory[0] && (ply < stack->Ply || ++priorMatches == 2))
                return true;
        }
        return false;
    }

    bool Search::TryVisitNode(Thread* thread)
    {
        if (ShouldStopSearch(thread))
            return false;
        if (!m_Limits.Infinite && m_Limits.Nodes > 0)
        {
            // Reserve one of the shared node slots before descending, including on helper threads.
            size_t nodes = m_LimitedNodes.load(std::memory_order_relaxed);
            do
            {
                if (nodes >= size_t(m_Limits.Nodes))
                {
                    m_Stopped = true;
                    return false;
                }
            } while (!m_LimitedNodes.compare_exchange_weak(nodes, nodes + 1, std::memory_order_relaxed));
        }
        // A worker alone writes its own counter; the UCI thread may sample it for reporting.
        thread->Nodes.store(thread->Nodes.load(std::memory_order_relaxed) + 1, std::memory_order_relaxed);
        return true;
    }

    bool Search::ShouldStopSearch(Thread* thread) const
    {
        if (m_ShouldStop || m_Stopped || (m_Cancelled && m_Cancelled->load(std::memory_order_relaxed)))
            return true;
        return !m_Limits.Infinite && (thread->Nodes.load(std::memory_order_relaxed) & 63) == 0 &&
            m_TimeManager.IsSearchComplete();
    }

    int Search::SelectBestMoveIndex(Thread* thread, int multipv, int skillLevel) const
    {
        if (skillLevel == 20 || multipv <= 1)
            return 0;
        std::mt19937 engine;
        engine.seed(time(nullptr));

        ValueType bestScore = thread->RootMoves[0].Score;
        ValueType delta = std::min<ValueType>(bestScore - thread->RootMoves[size_t(multipv) - 1].Score, PawnValueEg);
        ValueType weakness = 120 - 2 * skillLevel;
        ValueType maxScore = -VALUE_MATE;

        int bestIndex = 0;
        for (int i = 0; i < multipv; i++)
        {
            std::uniform_int_distribution<ValueType> dist(0, weakness);
            int push = (weakness * int(bestScore - thread->RootMoves[i].Score) + delta * dist(engine)) / 120;
            if (thread->RootMoves[i].Score + push >= maxScore)
            {
                maxScore = thread->RootMoves[i].Score + push;
                bestIndex = i;
            }
        }
        return bestIndex;
    }

    void Search::InitTimeManagement(const Position& position)
    {
        m_TimeManager.ClearTimeLimit();
        if (!m_Limits.Infinite)
        {
            if (m_Limits.Milliseconds >= 0)
            {
                // A fixed movetime is already the full search budget, not the game clock.
                m_TimeManager.SetOptimalTime(m_Limits.Milliseconds);
                m_TimeManager.SetMaxTime(m_Limits.Milliseconds);
            }
            else
            {
                int colorTime = position.ColorToMove == COLOR_WHITE ? m_Limits.WhiteTime : m_Limits.BlackTime;
                if (colorTime >= 0)
                {
                    int64_t allocatedTime = colorTime / 20;
                    if (m_Limits.MovesToGo > 0)
                        allocatedTime = int64_t(colorTime) * 3 / (2 * (std::min(m_Limits.MovesToGo, 100) + 1));
                    else
                    {
                        int increment =
                          position.ColorToMove == COLOR_WHITE ? m_Limits.WhiteIncrement : m_Limits.BlackIncrement;
                        if (increment > 0)
                            allocatedTime = int64_t(colorTime * (1 + position.TotalTurns / 40.0) / 16 + increment);
                    }

                    size_t overhead = std::min(MoveOverheadBufferMS, size_t(colorTime) / 4);
                    m_TimeManager.SetOptimalTime(std::clamp<int64_t>(allocatedTime, 0, colorTime));
                    m_TimeManager.SetMaxTime(size_t(colorTime) - overhead);
                }
            }
        }
        m_TimeManager.StartSearch();
    }

    void Search::CreateAndInitializeThreads(Position& position, int count)
    {
        m_Threads.resize(count);
        for (int i = 0; i < count; i++)
        {
            InitializeThread(position, &m_Threads[i], i);
        }
    }

    std::vector<RootMove> Search::GenerateRootMoves(
      const Position& position, const std::unordered_set<Move>& only) const
    {
        Move buffer[MAX_MOVES];
        MoveList list(buffer);
        list.FillLegal<ALL>(position);
        std::vector<RootMove> result;
        for (Move move : list)
        {
            if (only.empty() || only.find(move) != only.end())
            {
                RootMove mv;
                mv.Pv = {move};
                mv.Score = -VALUE_MATE;
                mv.PreviousScore = -VALUE_MATE;
                mv.SelDepth = 0;
                result.push_back(mv);
            }
        }
        return result;
    }

    void Search::InitializeThread(Position& position, Thread* thread, int index)
    {
        constexpr int count = Thread::StackOffset + 1;

        thread->PvBuffer[0] = MOVE_NONE;
        thread->Nodes = 0;
        thread->Depth = 1;
        thread->SelDepth = 0;
        thread->RootMoves = GenerateRootMoves(position, m_Limits.Only);
        thread->PositionHistory = std::make_unique<ZobristHash[]>(m_PositionHistory.size() + MAX_PLY + 1 + count);
        thread->Position = position;
        thread->PvIndex = 0;
        thread->ThreadIndex = index;
        if (!thread->Initialized)
        {
            ClearTable<Move, SQUARE_MAX, SQUARE_MAX>(thread->Tables.CounterMoves, MOVE_NONE);
            ClearTable<int16_t, COLOR_MAX, SQUARE_MAX, SQUARE_MAX>(thread->Tables.History, 0);
            ClearTable<int16_t, P_LIMIT, SQUARE_MAX, P_LIMIT * SQUARE_MAX>(thread->Tables.CounterMoveHistory, 0);
            thread->Initialized = true;
        }
        SearchStack* stackPtr = thread->Stack;
        ZobristHash* historyPtr = thread->PositionHistory.get() + std::max(0, (count - (int)m_PositionHistory.size()));

        for (int i = 0; i < m_PositionHistory.size(); i++)
        {
            *historyPtr++ = m_PositionHistory[i];
        }

        for (int i = 0; i < count; i++)
        {
            stackPtr->Ply = -count + i + 1;
            stackPtr->PV = thread->PvBuffer;
            stackPtr->Killers[0] = stackPtr->Killers[1] = MOVE_NONE;
            stackPtr->CurrentMove = MOVE_NONE;
            stackPtr->StaticEvaluation = VALUE_NONE;
            // historyPtr is one past the last *played* position: the root
            // lives there, not in the slot belonging to the previous mover.
            stackPtr->PositionHistory = historyPtr + stackPtr->Ply;
            stackPtr->MoveCount = 0;
            stackPtr->SkipMove = MOVE_NONE;
            stackPtr->PreviousArrival = COLOR_PIECE_NONE;
            stackPtr->LastNullPly = -1;
            stackPtr++;
        }
        stackPtr->Killers[0] = stackPtr->Killers[1] = MOVE_NONE;
    }

}
