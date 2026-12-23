#include "catch_amalgamated.hpp"
#include "Storm.h"

#include <algorithm>
#include <array>
#include <memory>
#include <vector>

namespace Test
{
    using namespace Storm;

    TEST_CASE("Both continuation lags retain the actual arrival after a promotion is recaptured", "[SearchHistory]")
    {
        Init();
        // White promotes on b8, then the black rook takes the new queen. The
        // two previous destinations coincide, but the two piece contexts must not.
        Position p = CreatePositionFromFEN("2r4k/1P6/8/8/8/8/8/4K3 w - - 0 1");
        auto tables = std::make_unique<SearchTables>();
        SearchStack frames[4]{};
        auto* root = frames + 1;
        const Move promotion = UCI::CreateMoveFromString(p, "b7b8q");
        REQUIRE(p.IsPseudoLegal(promotion));
        REQUIRE(p.IsLegal(promotion));
        UndoInfo promoteUndo{}, captureUndo{};
        p.ApplyMove(promotion, &promoteUndo);
        root[0].CurrentMove = promotion;
        root[1].PreviousArrival = p.GetPieceOnSquare(b8);
        const Move reply = UCI::CreateMoveFromString(p, "c8b8");
        REQUIRE(p.IsPseudoLegal(reply));
        REQUIRE(p.IsLegal(reply));
        p.ApplyMove(reply, &captureUndo);
        root[1].CurrentMove = reply;
        root[2].PreviousArrival = p.GetPieceOnSquare(b8);
        const Move quiet = CreateMove(e1, e2);
        REQUIRE(p.IsLegal(quiet));

        int16_t* cmh[MaxCmhPly];
        SetCounterMoveHistoryPointer(cmh, root + 2, &tables->CounterMoveHistory, 2);
        REQUIRE(cmh[0] == tables->CounterMoveHistory[BLACK_ROOK][b8]);
        REQUIRE(cmh[1] == tables->CounterMoveHistory[WHITE_QUEEN][b8]);
        const int slot = WHITE_KING * SQUARE_MAX + e2;
        AddToHistory(p, root + 2, cmh, tables.get(), quiet, 128);
        CHECK(tables->History[COLOR_WHITE][e1][e2] == 128);
        CHECK(tables->History[COLOR_BLACK][e1][e2] == 0);
        CHECK(tables->History[COLOR_WHITE][e2][e1] == 0);
        CHECK(tables->CounterMoveHistory[BLACK_ROOK][b8][slot] == 128);
        CHECK(tables->CounterMoveHistory[WHITE_QUEEN][b8][slot] == 128);
        CHECK(tables->CounterMoveHistory[WHITE_PAWN][b8][slot] == 0);
        CHECK(tables->CounterMoveHistory[WHITE_QUEEN][b8][BLACK_KING * SQUARE_MAX + e2] == 0);
        CHECK(GetHistoryScore(root + 2, p, cmh, quiet, tables.get()) == 384);

        root[1].CurrentMove = MOVE_NONE;
        SetCounterMoveHistoryPointer(cmh, root + 2, &tables->CounterMoveHistory, 2);
        CHECK(cmh[0] == nullptr);  // a null edge itself is not a learned move
        CHECK(cmh[1] == tables->CounterMoveHistory[WHITE_QUEEN][b8]);
        SetCounterMoveHistoryPointer(cmh, root, &tables->CounterMoveHistory, 0);
        CHECK(cmh[0] == nullptr);
        CHECK(cmh[1] == nullptr);
        p.UndoMove(reply, captureUndo);
        CHECK(p.GetPieceOnSquare(b8) == WHITE_QUEEN);
        p.UndoMove(promotion, promoteUndo);
        CHECK(p.GetPieceOnSquare(b7) == WHITE_PAWN);
    }

    TEST_CASE("History remains bounded at every search depth and reverses without wraparound", "[SearchHistory]")
    {
        Init();
        auto tables = std::make_unique<SearchTables>();
        const Position p = CreateStartingPosition();
        const Move quiet = CreateMove(b1,c3);
        const int slot = WHITE_KNIGHT * SQUARE_MAX + c3;
        int16_t* contexts[MaxCmhPly] = {tables->CounterMoveHistory[BLACK_PAWN][b5],
                                         tables->CounterMoveHistory[WHITE_KNIGHT][e4]};
        auto& main = tables->History[COLOR_WHITE][b1][c3];
        for (int depth = 1; depth <= MAX_PLY; ++depth)
        {
            const int amount = GetHistoryValue(depth);
            REQUIRE(amount > 0);
            REQUIRE(amount <= MAX_HISTORY_SCORE);
            const int before = main;
            AddToHistory(p, nullptr, contexts, tables.get(), quiet, amount);
            CHECK(main >= before);
            CHECK(main <= MAX_HISTORY_SCORE);
            CHECK(contexts[0][slot] == main);
            CHECK(contexts[1][slot] == main);
        }
        REQUIRE(main == MAX_HISTORY_SCORE);
        CHECK(GetHistoryScore(nullptr, p, contexts, quiet, tables.get()) == 3 * MAX_HISTORY_SCORE);
        AddToHistory(p, nullptr, contexts, tables.get(), quiet, -GetHistoryValue(MAX_PLY));
        REQUIRE(main == -MAX_HISTORY_SCORE);
        CHECK(GetHistoryScore(nullptr, p, contexts, quiet, tables.get()) == -3 * MAX_HISTORY_SCORE);
        AddToHistory(p, nullptr, contexts, tables.get(), quiet, -GetHistoryValue(1));
        CHECK(main == -MAX_HISTORY_SCORE);
        AddToHistory(p, nullptr, contexts, tables.get(), quiet, GetHistoryValue(1));
        CHECK(main > -MAX_HISTORY_SCORE);
        CHECK(tables->History[COLOR_BLACK][b1][c3] == 0);
    }

    TEST_CASE("A learned quiet reorders the legal list without duplicating or removing candidates", "[SearchHistory]")
    {
        Init();
        auto tables = std::make_unique<SearchTables>();
        const Position p = CreateStartingPosition();
        const Move hash = CreateMove(e2,e4), preferred = CreateMove(g1,f3), penalised = CreateMove(b1,c3);
        SearchStack frames[2]{};
        auto* f = frames + 1;
        int16_t* cmh[MaxCmhPly] = {nullptr,nullptr};
        AddToHistory(p, f, cmh, tables.get(), preferred, GetHistoryValue(8));
        AddToHistory(p, f, cmh, tables.get(), penalised, -GetHistoryValue(8));
        MoveSelector<ALL_MOVES> sel(p, f, hash, MOVE_NONE, f->Killers, tables.get());
        std::vector<Move> order;
        for (Move m; (m = sel.GetNextMove()) != MOVE_NONE;)
            if (p.IsLegal(m)) order.push_back(m);
        REQUIRE(order.size() == 20);
        CHECK(order[0] == hash);
        CHECK(order[1] == preferred);
        CHECK(order.back() == penalised);
        auto all = GetLegalMoves(p);
        std::sort(all.begin(), all.end());
        std::sort(order.begin(), order.end());
        CHECK(order == all);
    }
}
