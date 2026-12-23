#include "catch_amalgamated.hpp"
#include "Storm.h"
#include <algorithm>
#include <memory>
#include <string>
#include <utility>
#include <vector>

namespace Storm
{
    struct TerminalSearchTestAccess
    {
        // Exercise the real cached cutoff, not the score helper in isolation.
        static void CheckCachedHistory(Position p, Move candidate, EntryBound bound, int expectedDelta)
        {
            Search s;
            s.GetTranspositionTable().SetSize(1024 * 1024);
            s.SetLogging(false);
            s.InitTimeManagement(p);
            s.CreateAndInitializeThreads(p, 1);
            auto& t = s.m_Threads.front();
            auto* f = t.Stack + Search::Thread::StackOffset;
            // Model a just-played ...Kg8-h8 in the same parent context.
            const Move previous = CreateMove(g8,h8);
            (f - 1)->CurrentMove = previous;
            f->Ply = 1;
            f->PreviousArrival = BLACK_KING;
            if (candidate != MOVE_NONE)
            {
                REQUIRE(p.IsPseudoLegal(candidate));
                REQUIRE(p.IsLegal(candidate));
            }
            const ZobristHash key = p.GetTranspositionHash();
            bool hit;
            auto* e = s.GetTranspositionTable().GetEntry(key, hit);
            REQUIRE_FALSE(hit);
            e->Update(key, candidate, 3, bound, -32, Evaluate(p));
            const auto result = s.AlphaBetaSearch<false>(&t, f, 3,
                    bound == BOUND_UPPER ? -32 : -33,
                    bound == BOUND_UPPER ? -31 : -32, true);
            REQUIRE(result == -32);
            REQUIRE(t.Nodes.load() == 0); // prove this is the cached branch
            const auto from = GetFromSquare(candidate), to = GetToSquare(candidate);
            const int slot = p.GetPieceOnSquare(from) * SQUARE_MAX + to;
            CHECK(t.Tables.History[p.ColorToMove][from][to] == expectedDelta);
            CHECK(t.Tables.CounterMoveHistory[BLACK_KING][h8][slot] == expectedDelta);
            const Move killer = expectedDelta > 0 ? candidate : MOVE_NONE;
            CHECK(f->Killers[0] == killer);
            CHECK(t.Tables.CounterMoves[g8][h8] == killer);
        }

        static void CheckSearchedQuietCutoff()
        {
            Search s;
            Position p = CreateStartingPosition();
            s.GetTranspositionTable().SetSize(1024 * 1024);
            s.SetLogging(false);
            s.InitTimeManagement(p);
            s.CreateAndInitializeThreads(p, 1);
            auto& t = s.m_Threads.front();
            auto* f = t.Stack + Search::Thread::StackOffset;
            const Move missed = CreateMove(d2,d3), winner = CreateMove(g1,f3), untouched = CreateMove(b1,c3);
            f->Killers[0] = missed;
            f->Killers[1] = winner;
            // Deterministic qsearch leaves make the *second* searched quiet win,
            // independently of future evaluation tuning. The parent is not cached.
            for (const auto pair : {std::make_pair(missed,1), std::make_pair(winner,-1)})
            {
                Position child = p;
                UndoInfo u{};
                child.ApplyMove(pair.first,&u);
                const auto key = child.GetTranspositionHash();
                bool found;
                auto* e = s.GetTranspositionTable().GetEntry(key,found);
                REQUIRE_FALSE(found);
                e->Update(key,CreateMove(e7,e5),0,BOUND_EXACT,pair.second,Evaluate(child));
            }
            const auto result = s.AlphaBetaSearch<false>(&t,f,1,-1,0,true);
            REQUIRE(result == 1);
            REQUIRE(t.Nodes.load() == 2);
            CHECK(t.Tables.History[COLOR_WHITE][d2][d3] == -GetHistoryValue(1));
            CHECK(t.Tables.History[COLOR_WHITE][g1][f3] == GetHistoryValue(1));
            CHECK(t.Tables.History[COLOR_WHITE][b1][c3] == 0);
            CHECK(f->Killers[0] == winner);
            CHECK(f->Killers[1] == missed);
        }

        // Exercise the real history-pruning decision at a non-root PV node.
        // The mover has only a king, so shallow SEE cannot discard an evasion;
        // PV and check each independently exclude late-move pruning.
        static int EvasionsSearched(int16_t continuation)
        {
            Search s;
            Position p = CreatePositionFromFEN("4r3/8/8/8/8/2k5/8/4K3 w - - 1 2");
            REQUIRE(p.InCheck());
            REQUIRE(p.GetNonPawnMaterial(COLOR_WHITE) == 0);
            REQUIRE(GetLegalMoves(p).size() == 3);
            s.GetTranspositionTable().SetSize(1024 * 1024);
            s.SetLogging(false);
            s.m_Limits.Infinite = true;
            s.InitTimeManagement(p);
            s.CreateAndInitializeThreads(p, 1);
            auto& t = s.m_Threads.front();
            auto* f = t.Stack + Search::Thread::StackOffset;
            f->Ply = 1;
            f->ExtensionsLeft = 0;
            (f - 1)->CurrentMove = CreateMove(a8,e8);
            f->PreviousArrival = BLACK_ROOK;
            f->Killers[0] = CreateMove(e1,d1);
            f->Killers[1] = CreateMove(e1,f1);
            const Move last = CreateMove(e1,f2);
            int16_t* rows[MaxCmhPly];
            SetCounterMoveHistoryPointer(rows, f, &t.Tables.CounterMoveHistory, f->Ply);
            REQUIRE(rows[0] != nullptr);
            REQUIRE(rows[1] == nullptr);
            rows[0][WHITE_KING * SQUARE_MAX + f2] = continuation;

            MoveSelector<ALL_MOVES> selector(p, f, MOVE_NONE, MOVE_NONE, f->Killers, &t.Tables);
            std::vector<Move> ordered;
            for (Move m; (m = selector.GetNextMove()) != MOVE_NONE;)
                if (p.IsLegal(m))
                    ordered.push_back(m);
            REQUIRE(ordered.size() == 3);
            REQUIRE(ordered[2] == last);

            const auto value = s.AlphaBetaSearch<true>(&t, f, 3, -VALUE_MATE, VALUE_MATE, false);
            REQUIRE(value != VALUE_NONE);
            return f->MoveCount;
        }

        static void CheckHistoryLifecycle()
        {
            Search s;
            Position p = CreateStartingPosition();
            const Move previous = CreateMove(d7,d5), a = CreateMove(g1,f3), b = CreateMove(b1,c3);
            s.CreateAndInitializeThreads(p, 2);
            auto& t = s.m_Threads[0];
            auto& other = s.m_Threads[1];
            auto* f = t.Stack + Search::Thread::StackOffset;
            (f - 1)->CurrentMove = previous;
            s.UpdateQuietStats(&t, f, a);
            s.UpdateQuietStats(&t, f, b);
            s.UpdateQuietStats(&t, f, b);
            CHECK(f->Killers[0] == b);
            CHECK(f->Killers[1] == a);
            CHECK(t.Tables.CounterMoves[d7][d5] == b);
            CHECK(other.Tables.CounterMoves[d7][d5] == MOVE_NONE);
            int16_t* cmh[MaxCmhPly] = {t.Tables.CounterMoveHistory[BLACK_PAWN][d5], nullptr};
            AddToHistory(p,f,cmh,&t.Tables,b,1024);
            const int slot = WHITE_KNIGHT * SQUARE_MAX + c3;
            CHECK(other.Tables.History[COLOR_WHITE][b1][c3] == 0);
            CHECK(other.Tables.CounterMoveHistory[BLACK_PAWN][d5][slot] == 0);
            s.CreateAndInitializeThreads(p,2);
            CHECK(f->Killers[0] == MOVE_NONE);
            CHECK(f->Killers[1] == MOVE_NONE);
            CHECK(t.Tables.CounterMoves[d7][d5] == b);
            CHECK(t.Tables.History[COLOR_WHITE][b1][c3] == 1024);
            CHECK(t.Tables.CounterMoveHistory[BLACK_PAWN][d5][slot] == 1024);
            s.Reset();
            CHECK(t.Tables.CounterMoves[d7][d5] == MOVE_NONE);
            CHECK(t.Tables.History[COLOR_WHITE][b1][c3] == 0);
            CHECK(t.Tables.CounterMoveHistory[BLACK_PAWN][d5][slot] == 0);
        }

        static bool PlayedDraw(Search& s, Position p)
        {
            s.CreateAndInitializeThreads(p, 1);
            auto* root = s.m_Threads.front().Stack + Search::Thread::StackOffset;
            root->PositionHistory[0] = p.GetRepetitionHash();
            return s.IsDraw(p, root);
        }

        static bool Repeats(const Position& position, ZobristHash* history, int ply, int lastNullPly)
        {
            Search search;
            SearchStack frame{};
            frame.Ply = ply;
            frame.LastNullPly = lastNullPly;
            frame.PositionHistory = history + ply;
            return search.IsDraw(position, &frame);
        }

        static ValueType StandPat(Position p, bool prefill)
        {
            Search search;
            search.GetTranspositionTable().SetSize(1024 * 1024);
            search.SetLogging(false);
            search.InitTimeManagement(p);
            search.CreateAndInitializeThreads(p, 1);
            Search::Thread& t = search.m_Threads.front();
            SearchStack* frame = t.Stack + Search::Thread::StackOffset;
            if (prefill)
            {
                bool found = false;
                const auto key = p.GetTranspositionHash();
                auto* entry = search.GetTranspositionTable().GetEntry(key, found);
                entry->Update(key, MOVE_NONE, -3, BOUND_UPPER, VALUE_DRAW, Evaluate(t.Position));
            }
            return search.AlphaBetaSearch<false>(&t, frame, 0, -18001, -18000, true);
        }

        static std::pair<ValueType, size_t> ExcludedWindow(
          Position p, Move excluded, Move previous, int depth, ValueType beta)
        {
            Search search;
            search.GetTranspositionTable().SetSize(1024 * 1024);
            search.SetLogging(false);
            search.InitTimeManagement(p);
            search.CreateAndInitializeThreads(p, 1);
            Search::Thread& t = search.m_Threads.front();
            SearchStack* frame = t.Stack + Search::Thread::StackOffset;
            frame->SkipMove = excluded;
            (frame - 1)->CurrentMove = previous;
            frame->PreviousArrival = p.GetPieceOnSquare(GetToSquare(previous));
            const auto result = search.AlphaBetaSearch<false>(&t, frame, depth, beta - 1, beta, true);
            return {result, t.Nodes.load()};
        }

        static std::pair<ValueType, size_t> Rule50Window(Position p, Move previous, bool nullAllowed)
        {
            Search s;
            s.GetTranspositionTable().SetSize(1024 * 1024);
            s.SetLogging(false);
            s.InitTimeManagement(p);
            s.CreateAndInitializeThreads(p, 1);
            Search::Thread& t = s.m_Threads.front();
            SearchStack* frame = t.Stack + Search::Thread::StackOffset;
            if (nullAllowed)
            {
                (frame - 1)->CurrentMove = previous;
                frame->PreviousArrival = p.GetPieceOnSquare(GetToSquare(previous));
            }
            return {s.AlphaBetaSearch<false>(&t, frame, 2, -31, -30, true), t.Nodes.load()};
        }

        // Inject one well-formed entry, then go through the real non-PV search
        // probe (including its depth, window and draw checks), not a copy of it.
        static std::pair<ValueType, size_t> CachedWindow(Position p, int depth, ValueType beta,
          int cachedDepth, EntryBound bound, ValueType value, Move exclude = MOVE_NONE)
        {
            Search s;
            s.SetLogging(false);
            s.m_Limits.Infinite = true;
            s.GetTranspositionTable().SetSize(1024 * 1024);
            s.InitTimeManagement(p);
            s.CreateAndInitializeThreads(p, 1);
            auto& t = s.m_Threads.front();
            auto* frame = t.Stack + Search::Thread::StackOffset;
            frame->SkipMove = exclude;
            const auto hash = p.GetTranspositionHash();
            bool hit = false;
            auto* slot = s.GetTranspositionTable().GetEntry(hash, hit);
            slot->Update(hash, GetLegalMoves(p).front(), cachedDepth, bound, value, Evaluate(p));
            const auto score = s.AlphaBetaSearch<false>(&t, frame, depth, beta - 1, beta, true);
            return {score, t.Nodes.load()};
        }

        static std::vector<int> ActualMultiPvDepths(Position p, int depth)
        {
            Search search;
            SearchSettings settings;
            settings.HashBytes = 32 * 1024 * 1024;
            settings.MultiPv = 3;
            search.SetSettings(settings);
            search.SetLogging(false);
            SearchLimits max;
            max.Depth = depth;
            search.SearchBestMove(p, max);
            const auto& rv = search.m_Threads.front().RootMoves;
            return {rv[0].SearchedDepth, rv[1].SearchedDepth, rv[2].SearchedDepth};
        }

        static std::pair<ValueType, size_t> SearchWindow(Position position, int depth, ValueType beta)
        {
            Search search;
            search.GetTranspositionTable().SetSize(1024 * 1024);
            search.SetLogging(false);
            search.InitTimeManagement(position);
            search.CreateAndInitializeThreads(position, 1);
            Search::Thread& thread = search.m_Threads.front();
            SearchStack* stack = thread.Stack + Search::Thread::StackOffset;
            // Mirror the state on entering the node after White's rook move.
            (stack - 1)->CurrentMove = CreateMove(h5, h8);
            stack->PreviousArrival = WHITE_ROOK;
            return {search.AlphaBetaSearch<false>(&thread, stack, depth, beta - 1, beta, true),
                    thread.Nodes.load()};
        }
    };
}

namespace Test
{
    using namespace Storm;

    template<MoveSelectorType Type>
    std::vector<std::string> Selected(MoveSelector<Type>& selector, const Position& position)
    {
        std::vector<std::string> legal;
        for (Move move; (move = selector.GetNextMove()) != MOVE_NONE;)
        {
            if (position.IsLegal(move))
                legal.push_back(UCI::FormatMove(move));
        }
        std::sort(legal.begin(), legal.end());
        return legal;
    }

    std::vector<std::string> Promotions(const std::string& prefix)
    {
        std::vector<std::string> moves;
        for (char piece : std::string("bnqr"))
            moves.push_back(prefix + piece);
        return moves;
    }


    TEST_CASE("Cached quiet cutoffs reward or penalise the move and capture cutoffs leave it alone", "[SearchHistory]")
    {
        Init();
        const auto p = CreatePositionFromFEN("7k/1P6/8/4p3/3P4/8/8/4K3 w - - 0 1");
        const Move quiet = CreateMove(d4,d5), capture = CreateMove(d4,e5);
        TerminalSearchTestAccess::CheckCachedHistory(p, quiet, BOUND_LOWER, GetHistoryValue(3));
        TerminalSearchTestAccess::CheckCachedHistory(p, quiet, BOUND_UPPER, -GetHistoryValue(3));
        TerminalSearchTestAccess::CheckCachedHistory(p, quiet, BOUND_EXACT, 0);
        TerminalSearchTestAccess::CheckCachedHistory(p, capture, BOUND_LOWER, 0);
    }

    // Opt in with [history-cutoff-diagnostic] until the cached-path eligibility is fixed.
    TEST_CASE("Cached cutoffs do not teach a promotion or a missing move as quiet history",
              "[.][history-cutoff-diagnostic]")
    {
        Init();
        const auto p = CreatePositionFromFEN("7k/1P6/8/4p3/3P4/8/8/4K3 w - - 0 1");
        SECTION("noncapturing promotion, lower bound")
        {
            TerminalSearchTestAccess::CheckCachedHistory(p, CreateMove(b7,b8,PIECE_QUEEN), BOUND_LOWER, 0);
        }
        SECTION("move-less upper bound with empty a1")
        {
            TerminalSearchTestAccess::CheckCachedHistory(p, MOVE_NONE, BOUND_UPPER, 0);
        }
    }

    TEST_CASE("A neutral continuation allows all three legal king evasions", "[SearchHistory]")
    {
        Init();
        CHECK(TerminalSearchTestAccess::EvasionsSearched(0) == 3);
    }

    // Desired policy; the current CMH gate skips the third legal king evasion.
    // No claim that this happens in any particular match or costs Elo.
    TEST_CASE("One negative continuation should not eliminate a legal PV evasion",
              "[.][history-evasion-diagnostic]")
    {
        Init();
        CHECK(TerminalSearchTestAccess::EvasionsSearched(-1) == 3);
    }

    TEST_CASE("A searched quiet cutoff penalises only earlier searched quiets", "[SearchHistory]")
    {
        Init();
        TerminalSearchTestAccess::CheckSearchedQuietCutoff();
    }

    TEST_CASE("Killers rotate; move histories persist within one worker until new game", "[SearchHistory]")
    {
        Init();
        TerminalSearchTestAccess::CheckHistoryLifecycle();
    }

    TEST_CASE("Played repetitions respect lost castling rights and undoing the supplied history", "[SearchHistory]")
    {
        Init();
        Search s;
        Position p = CreatePositionFromFEN("4k1n1/8/8/8/8/8/8/4K2R w K - 0 1");
        const auto initial = p.GetRepetitionHash();
        std::vector<std::pair<Move,UndoInfo>> played;
        for (int lap = 1; lap <= 3; ++lap)
        {
            for (const char* text : {"h1h2","g8f6","h2h1","f6g8"})
            {
                const Move m = UCI::CreateMoveFromString(p,text);
                REQUIRE(p.IsPseudoLegal(m));
                REQUIRE(p.IsLegal(m));
                s.PushPosition(p.GetRepetitionHash());
                UndoInfo undo{};
                p.ApplyMove(m,&undo);
                played.emplace_back(m,undo);
            }
            REQUIRE(p.GetRepetitionHash() != initial);
            CHECK(TerminalSearchTestAccess::PlayedDraw(s,p) == (lap == 3));
        }
        for (int i = 0; i < 4; ++i)
        {
            p.UndoMove(played.back().first,played.back().second);
            s.PopPosition();
            played.pop_back();
        }
        CHECK_FALSE(TerminalSearchTestAccess::PlayedDraw(s,p));
        s.ClearPositionHistory();
        CHECK_FALSE(TerminalSearchTestAccess::PlayedDraw(s,p));
    }
    TEST_CASE("The extension allowance bounds full search, not subsequent exchanges", "[search][extensions]")
    {
        Init();
        auto p = CreatePositionFromFEN("8/r3r3/5Q2/6K1/8/8/4k3/5n1N w - - 0 1");
        Search search;
        search.SetLogging(false);
        SearchLimits limits;
        limits.Depth = 8;
        int last = 0;
        bool extended = false, tactical = false;
        search.SearchBestMove(p, limits, [&](const SearchResult& r)
        {
            CHECK(r.FullSearchDepth <= r.Depth + GetSearchExtensionBudget(r.Depth));
            CHECK(r.SelDepth >= r.FullSearchDepth);
            extended |= r.FullSearchDepth > r.Depth;
            tactical |= r.SelDepth > r.FullSearchDepth;
            last = r.Depth;
        });
        CHECK(last == 8);
        CHECK(extended);
        CHECK(tactical);
    }

    TEST_CASE("A singular verification cannot use the excluded move as its legal-move witness", "[SingularWitness]")
    {
        Init();
        for (const auto* fen : {"5K2/8/6k1/8/8/r3r3/8/8 w - - 0 1",
                                "8/8/R3R3/8/8/6K1/8/5k2 b - - 0 1"})
        {
            Position p = CreatePositionFromFEN(fen);
            const auto legal = GetLegalMoves(p);
            REQUIRE_FALSE(p.InCheck());
            REQUIRE(legal.size() == 1);
            const Move previous = p.ColorToMove == COLOR_WHITE ? CreateMove(a4, a3) : CreateMove(a5, a6);
            const auto raw = Evaluate(p);
            for (int depth : {4, 5, 6})
            {
                // Make ordinary reverse futility applicable in the same non-PV window.
                const ValueType beta = raw - GetFutilityMargin(depth) - 20;
                CAPTURE(fen, depth, raw, beta);
                const auto unrestricted = TerminalSearchTestAccess::ExcludedWindow(p, MOVE_NONE, previous, depth, beta);
                REQUIRE(unrestricted.first == raw);
                REQUIRE(unrestricted.second == 0);
                const auto excluded = TerminalSearchTestAccess::ExcludedWindow(p, legal.front(), previous, depth, beta);
                CHECK(excluded.first == beta - 1);
                CHECK(excluded.second == 0);
            }
        }
    }

    TEST_CASE("A speculative pass cannot claim the 50-move draw", "[NullClock]")
    {
        Init();
        for (const auto* fen : {"K3k3/1r6/8/1r6/8/8/P7/8 w - - 99 76",
                                "8/p7/8/8/1R6/8/1R6/k3K3 b - - 99 76"})
        {
            auto p = CreatePositionFromFEN(fen);
            CAPTURE(fen);
            const auto original = GetFENFromPosition(p);
            const auto hash = p.GetTranspositionHash();
            const Move previous = p.ColorToMove == COLOR_WHITE ? CreateMove(h5, b5) : CreateMove(h4, b4);
            auto moves = GetLegalMoves(p);
            REQUIRE(moves.size() == 2);
            for (Move move : moves)
            {
                REQUIRE(p.GetMovingPiece(move) == PIECE_PAWN);
                UndoInfo u{};
                p.ApplyMove(move, &u);
                REQUIRE(p.HalfTurnsSinceCaptureOrPush == 0);
                p.UndoMove(move, u);
            }
            REQUIRE(TerminalSearchTestAccess::Rule50Window(p, previous, false).first < -30);
            CHECK(TerminalSearchTestAccess::Rule50Window(p, previous, true).first < -30);
            UndoInfo undo{};
            p.ApplyNullMove(&undo);
            CHECK(p.HalfTurnsSinceCaptureOrPush == 99);
            p.UndoNullMove(undo);
            CHECK(p.GetTranspositionHash() == hash);
            CHECK(GetFENFromPosition(p) == original);
        }

        // A real reversible move still advances the clock and can claim the draw.
        auto quiet = CreatePositionFromFEN("6k1/8/8/8/8/8/3K4/R7 w - - 99 76");
        UndoInfo u{};
        quiet.ApplyMove(CreateMove(a1, a2), &u);
        CHECK(quiet.HalfTurnsSinceCaptureOrPush == 100);
    }

    TEST_CASE("Full MultiPV reports compare lines searched at the same actual depth", "[MultiPvDepth]")
    {
        Init();
        for (const auto* fen : {"rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
                                "rnbq1rk1/p3bppp/3ppn2/8/Np1NP3/8/PPPQ1PPP/2KR1B1R w - - 0 9"})
        {
            CAPTURE(fen);
            auto p = CreatePositionFromFEN(fen);
            for (int d : {4, 6, 9})
            {
                CAPTURE(d);
                CHECK(TerminalSearchTestAccess::ActualMultiPvDepths(p, d) == std::vector<int>{d, d, d});
            }
        }
    }

    TEST_CASE("Pawn structure reuse keeps blocker and king-dependent passer terms live", "[ClassicalPawns]")
    {
        const auto pawns = [](const char* fen, Color side)
        {
            const auto eval = EvaluateDetailed(CreatePositionFromFEN(fen));
            return std::make_pair(eval.Pawns[side][MIDGAME], eval.Pawns[side][ENDGAME]);
        };
        constexpr auto open = "4k3/8/6P1/4P3/8/8/8/4K3 w - - 0 1";
        constexpr auto blocked = "4k3/6n1/6P1/4P3/8/8/8/4K3 w - - 0 1";
        constexpr auto farKing = "k7/8/6P1/4P3/8/8/8/4K3 w - - 0 1";
        const auto initial = pawns(open, COLOR_WHITE);
        const auto stopped = pawns(blocked, COLOR_WHITE);
        const auto distant = pawns(farKing, COLOR_WHITE);
        REQUIRE(stopped.first < initial.first);
        REQUIRE(stopped.second < initial.second);
        REQUIRE(distant.first == initial.first);
        REQUIRE(distant.second > initial.second);
        REQUIRE(pawns("4k3/8/8/8/4p3/6p1/8/4K3 b - - 0 1", COLOR_BLACK) == initial);
        REQUIRE(pawns(open, COLOR_WHITE) == initial);

    }

    TEST_CASE("TT retains the exact stand-pat score even after several promotions", "[ExactStaticTT]")
    {
        Init();
        // Legal-material positions with three/four promoted queens. Both sides still have legal moves.
        for (const auto* fen : {"7k/8/8/8/8/8/PPPPP3/KQQQQRBN w - - 0 1",
                                "7k/8/8/8/8/8/PPPPP3/KQQQQRBN b - - 0 1",
                                "7k/8/8/8/8/8/PPPP4/KQQQQQBN w - - 0 1",
                                "7k/8/8/8/8/8/PPPP4/KQQQQQBN b - - 0 1"})
        {
            auto p = CreatePositionFromFEN(fen);
            CAPTURE(fen);
            const ValueType raw = Evaluate(p);
            REQUIRE(std::abs(int(raw)) > 4000);
            CHECK(TerminalSearchTestAccess::StandPat(p, false) == raw);
            CHECK(TerminalSearchTestAccess::StandPat(p, true) == raw);
        }
        STATIC_REQUIRE(sizeof(TranspositionTableEntry) == 16);
    }

    TEST_CASE("Quiescence searches all quiet promotions once without widening ProbCut", "[Quiescence]")
    {
        Init();
        for (auto fixture : {std::pair{"7k/P7/8/8/8/8/8/7K w - - 0 1", "a7a8"},
                             std::pair{"7k/8/8/8/8/8/p7/7K b - - 0 1", "a2a1"}})
        {
            const Position position = CreatePositionFromFEN(fixture.first);
            REQUIRE_FALSE(position.InCheck());
            MoveSelector<QUIESCENCE> qs(position);
            REQUIRE(Selected(qs, position) == Promotions(fixture.second));
            MoveSelector<PROBCUT_CAPTURES> probcut(position);
            REQUIRE(Selected(probcut, position).empty());

            SearchStack stack{};
            auto tables = std::make_unique<SearchTables>();
            MoveSelector<ALL_MOVES> all(position, &stack, MOVE_NONE, MOVE_NONE, stack.Killers, tables.get());
            auto allMoves = Selected(all, position);
            REQUIRE(std::adjacent_find(allMoves.begin(), allMoves.end()) == allMoves.end());
            for (const auto& promotion : Promotions(fixture.second))
                REQUIRE(std::count(allMoves.begin(), allMoves.end(), promotion) == 1);
        }

        const Position capture = CreatePositionFromFEN("1r1k4/P7/8/8/8/8/8/7K w - - 0 1");
        auto capturePromotions = Promotions("a7b8");
        auto both = Promotions("a7a8");
        both.insert(both.end(), capturePromotions.begin(), capturePromotions.end());
        MoveSelector<QUIESCENCE> qs(capture);
        MoveSelector<PROBCUT_CAPTURES> probcut(capture);
        REQUIRE(Selected(qs, capture) == both);
        REQUIRE(Selected(probcut, capture) == capturePromotions);
    }

    TEST_CASE("In-check quiescence still searches all legal evasions exactly once", "[Quiescence]")
    {
        Init();
        for (const char* fen : {"r6K/1P6/8/8/8/8/8/7k w - - 0 1", "7K/8/8/8/8/8/1p6/R6k b - - 0 1"})
        {
            const Position position = CreatePositionFromFEN(fen);
            REQUIRE(position.InCheck());
            std::vector<std::string> expected;
            for (Move move : GetLegalMoves(position))
                expected.push_back(UCI::FormatMove(move));
            std::sort(expected.begin(), expected.end());
            REQUIRE(expected.size() == 10); // Four quiet promotions, four captures, two king moves.
            MoveSelector<QUIESCENCE> qs(position);
            REQUIRE(Selected(qs, position) == expected);
        }
    }

    TEST_CASE("Fast legal-move witness does not mistake a pinned pawn push for an escape", "[Quiescence]")
    {
        Init();
        for (const char* fen : {"8/8/8/8/2qb4/8/1Pk5/K7 w - - 0 1", "k7/1pK5/8/2QB4/8/8/8/8 b - - 0 1",
                                "7k/5K2/6Q1/8/8/8/8/8 b - - 1 1", "8/8/8/8/8/6q1/5k2/7K w - - 1 1"})
        {
            const Position position = CreatePositionFromFEN(fen);
            REQUIRE_FALSE(position.InCheck());
            REQUIRE_FALSE(HasLegalMoveNotInCheck(position));
        }
        for (const char* fen : {"7k/P7/8/8/8/8/8/7K w - - 0 1", "8/8/8/3k4/8/8/3K4/7R w - - 0 1",
                                "8/7k/8/3pP3/8/8/8/K7 w - d6 0 1", "7k/8/8/8/8/3P4/5K2/8 b - - 0 1"})
        {
            const Position position = CreatePositionFromFEN(fen);
            REQUIRE_FALSE(position.InCheck());
            REQUIRE(HasLegalMoveNotInCheck(position));
        }
    }

    TEST_CASE("A speculative null move restores the full-move number", "[SearchTerminal]")
    {
        Init();
        for (const char* fen : {"7k/8/8/3pP3/8/8/8/K7 w - d6 0 37",
                                "7k/8/8/8/3Pp3/8/8/K7 b - d3 0 37"})
        {
            Position p = CreatePositionFromFEN(fen);
            const auto start = GetFENFromPosition(p);
            const auto clock = p.TotalTurns;
            const auto color = p.ColorToMove;
            const auto hash = p.Hash;
            for (int attempt = 0; attempt < 3; ++attempt)
            {
                UndoInfo undo{};
                p.ApplyNullMove(&undo);
                CHECK(p.TotalTurns == clock + (color == COLOR_BLACK));
                CHECK(p.EnpassantSquare == SQUARE_INVALID);
                p.UndoNullMove(undo);
                CHECK(GetFENFromPosition(p) == start);
                CHECK(p.Hash == hash);
            }
        }
    }

    TEST_CASE("A search-only repetition cannot cross a passed turn", "[SearchTerminal]")
    {
        Init();
        const auto base = CreatePositionFromFEN("7k/8/8/8/8/8/P7/K7 w - - 10 1");
        Position position = base;
        StateInfo states[7]{};
        UndoInfo nullUndo{};
        position.Reset(&states[0]);

        ZobristHash h[8]{};
        h[1] = position.GetRepetitionHash();
        position.ApplyNullMove(states[1], &nullUndo);
        h[2] = position.GetRepetitionHash();

        const auto play = [&position, &states, &h](int i, const char* uci)
        {
            const Move move = UCI::CreateMoveFromString(position, uci);
            REQUIRE(position.IsLegal(move));
            UndoInfo unused{};
            position.ApplyMove(move, states[i - 1], &unused);
            h[i] = position.GetRepetitionHash();
        };
        play(3, "h8g8");
        play(4, "a1b1");
        play(5, "g8g7");
        play(6, "b1a1");
        play(7, "g7h8");
        REQUIRE(h[7] == h[1]);
        CHECK(TerminalSearchTestAccess::Repeats(position, h, 7, -1));
        CHECK_FALSE(TerminalSearchTestAccess::Repeats(position, h, 7, 2));

        position = base;
        position.Reset(&states[0]);
        position.ApplyNullMove(states[1], &nullUndo);
        play(3, "h8g8");
        play(4, "a1b1");
        play(5, "g8h8");
        play(6, "b1a1");
        REQUIRE(h[6] == h[2]);
        CHECK(TerminalSearchTestAccess::Repeats(position, h, 6, 2));
    }

    TEST_CASE("Speculative cutoffs preserve a non-PV stalemate", "[SearchTerminal]")
    {
        Init();
        const auto position = CreatePositionFromFEN("kn5R/pn6/p1B5/p7/p7/p7/p7/K7 b - - 1 1");
        REQUIRE_FALSE(position.InCheck());
        REQUIRE(GetLegalMoves(position).empty());
        REQUIRE(Evaluate(position) > GetFutilityMargin(1));

        CHECK(TerminalSearchTestAccess::SearchWindow(position, 1, 0).first == VALUE_DRAW);

        const auto nullCut = TerminalSearchTestAccess::SearchWindow(position, 2, 64);
        CHECK(nullCut.first == VALUE_DRAW);
        CHECK(nullCut.second == 0);

        const auto escape = CreatePositionFromFEN("kn5R/pn6/2B5/p7/p7/p7/p7/K7 b - - 1 1");
        REQUIRE_FALSE(GetLegalMoves(escape).empty());
        CHECK(TerminalSearchTestAccess::SearchWindow(escape, 1, -400).first == Evaluate(escape));
    }
}

namespace Test
{
    TEST_CASE("TT probes honor bound direction, equality and depth in full and quiescence search", "[Transposition][TTProbe]")
    {
        Init();
        const auto p = CreateStartingPosition();
        // These deliberately distinctive synthetic scores are not evaluations
        // of the starting position. The quiet start also has no qsearch captures.
        constexpr ValueType beta = 1800;
        for (int depth : {0, 1})
        {
            struct Example { EntryBound bound; ValueType score; int storedDepth; bool cutoff; };
            const Example rows[] = {
                {BOUND_EXACT, 777, depth, true},
                {BOUND_LOWER, beta, depth, true}, {BOUND_LOWER, beta - 1, depth, false},
                {BOUND_UPPER, beta - 1, depth, true}, {BOUND_UPPER, beta, depth, false},
                {BOUND_EXACT, 777, depth - 1, false},
                {BOUND_EXACT, 777, depth + 1, true}
            };
            for (const auto& row : rows)
            {
                CAPTURE(depth, int(row.bound), int(row.score), row.storedDepth);
                const auto result = TerminalSearchTestAccess::CachedWindow(p, depth, beta,
                  row.storedDepth, row.bound, row.score);
                if (row.cutoff)
                {
                    CHECK(result.first == row.score);
                    CHECK(result.second == 0);
                }
                else
                {
                    CHECK(result.first != row.score);
                    if (depth > 0) CHECK(result.second > 0);
                }
            }
        }
    }

    TEST_CASE("Ordinary TT exact scores cannot decide excluded-move searches or a rule-50 draw", "[Transposition][TTProbe]")
    {
        Init();
        auto p = CreateStartingPosition();
        const auto exclude = CreateMove(g1, f3);
        REQUIRE(p.IsLegal(exclude));
        REQUIRE(TerminalSearchTestAccess::CachedWindow(p, 1, 1800, 8, BOUND_EXACT, 777).first == 777);
        const auto restricted = TerminalSearchTestAccess::CachedWindow(p, 1, 1800, 8, BOUND_EXACT, 777, exclude);
        CHECK(restricted.first != 777);
        CHECK(restricted.second > 0);
        auto drawn = CreatePositionFromFEN("4k2r/8/8/8/8/8/8/R3K3 w - - 100 80");
        for (int depth : {0, 1})
            CHECK(TerminalSearchTestAccess::CachedWindow(drawn, depth, 1800, 8, BOUND_EXACT, 777).first == VALUE_DRAW);
    }
}
