#include "catch_amalgamated.hpp"
#include "Storm.h"

namespace Test
{
    using namespace Storm;

    TEST_CASE("TT scores preserve node-relative mate distance when reached at another ply", "[Transposition][TTProbe]")
    {
        // The same board is seven half-moves from mate, but six plies closer
        // to the root the second time. Ordinary evaluation scores never shift.
        const ZobristHash key(0xabcdeULL);
        TranspositionTable table(1024 * 1024);
        bool hit;
        for (int sign : {-1, 1})
        {
            for (int distance : {0, 7, MAX_PLY - 13})
            {
                CAPTURE(sign, distance);
                auto* entry = table.GetEntry(key, hit);
                const auto scoreAtPly13 = ValueType(sign * (VALUE_MATE - 13 - distance));
                entry->Update(key, CreateMove(g1, f3), 4, BOUND_EXACT, GetValueForTT(scoreAtPly13, 13), 23);
                const auto* stored = table.GetEntry(key, hit);
                REQUIRE(hit);
                CHECK(stored->GetValue() == sign * (VALUE_MATE - distance));
                CHECK(GetValueFromTT(stored->GetValue(), 7) == sign * (VALUE_MATE - 7 - distance));
            }
            const auto notMate = ValueType(sign * (MateIn(MAX_PLY) - 1));
            CHECK(GetValueForTT(notMate, 13) == notMate);
            CHECK(GetValueFromTT(notMate, 7) == notMate);
        }
    }

    TEST_CASE("A colliding position is a miss, not a source of score, depth or static evaluation", "[Transposition][TTProbe]")
    {
        TranspositionTable table(1024 * 1024);
        const ZobristHash a(0x1111000012345678ULL), b(0x2222000012345678ULL);
        REQUIRE(table.HashToIndex(a.Hash) == table.HashToIndex(b.Hash));
        bool hit;
        auto* first = table.GetEntry(a, hit);
        REQUIRE_FALSE(hit);
        first->Update(a, MOVE_NONE, 18, BOUND_UPPER, -420, -31);
        const Move order = CreateMove(g1, f3);
        first->Update(a, order, 1, BOUND_LOWER, 848, 44);
        auto* retained = table.GetEntry(a, hit);
        REQUIRE(hit);
        CHECK(retained->GetDepth() == 18);
        CHECK(retained->GetMove() == order);
        CHECK(retained->GetBound() == BOUND_UPPER);
        CHECK(retained->GetValue() == -420);
        CHECK(retained->GetStaticEvaluation() == -31);
        auto* second = table.GetEntry(b, hit);
        REQUIRE_FALSE(hit);
        const Move reply = CreateMove(b8, c6);
        second->Update(b, reply, 1, BOUND_LOWER, 848, 44);
        table.GetEntry(a, hit);
        CHECK_FALSE(hit);
        const auto* now = table.GetEntry(b, hit);
        REQUIRE(hit);
        CHECK(now->GetMove() == reply);
        CHECK(now->GetDepth() == 1);
        CHECK(now->GetBound() == BOUND_LOWER);
        CHECK(now->GetValue() == 848);
        CHECK(now->GetStaticEvaluation() == 44);
        table.SetSize(2 * 1024 * 1024);
        table.GetEntry(b, hit);
        CHECK_FALSE(hit);
    }

    TEST_CASE("TT identity agrees across transposed moves but not changed rights or rule clock", "[Transposition][TTProbe]")
    {
        Init();
        const auto play = [](std::initializer_list<const char*> moves) {
            auto p = CreateStartingPosition();
            for (const auto* text : moves)
            {
                const Move mv = UCI::CreateMoveFromString(p, text);
                REQUIRE(p.IsLegal(mv));
                UndoInfo undo{};
                p.ApplyMove(mv, &undo);
            }
            return p;
        };
        const auto a = play({"g1f3", "g8f6", "b1c3", "b8c6"});
        const auto b = play({"b1c3", "b8c6", "g1f3", "g8f6"});
        REQUIRE(GetFENFromPosition(a) == GetFENFromPosition(b));
        CHECK(a.GetTranspositionHash() == b.GetTranspositionHash());

        const auto key = [](const char* fen) { return CreatePositionFromFEN(fen).GetTranspositionHash(); };
        const auto baseline = key("r3k2r/8/8/3pP3/8/8/8/R3K2R w KQkq d6 0 25");
        CHECK(baseline != key("r3k2r/8/8/3pP3/8/8/8/R3K2R w KQkq - 0 25"));
        CHECK(baseline != key("r3k2r/8/8/3pP3/8/8/8/R3K2R w Qkq d6 0 25"));
        const auto noEp = key("r3k2r/8/8/3pP3/8/8/8/R3K2R w KQkq - 0 25");
        CHECK(noEp != key("r3k2r/8/8/3pP3/8/8/8/R3K2R b KQkq - 0 25"));
        CHECK(noEp != key("r3k2r/8/8/3pP3/8/8/8/R3K2R w KQkq - 99 25"));
    }

    TEST_CASE("A warm and a cleared TT both find the unique immediate mate", "[Transposition][TTProbe]")
    {
        Init();
        const auto p = CreatePositionFromFEN("7k/8/5KQ1/8/8/8/8/8 w - - 0 1");
        Search search;
        search.SetLogging(false);
        SearchLimits limit;
        limit.Depth = 3;
        for (int pass = 0; pass < 3; ++pass)
        {
            CAPTURE(pass);
            if (pass == 2)
                search.GetTranspositionTable().Clear();
            bool hit;
            search.GetTranspositionTable().GetEntry(p.GetTranspositionHash(), hit);
            REQUIRE(hit == (pass == 1));
            const auto best = search.SearchBestMove(p, limit).Move;
            REQUIRE(best == CreateMove(g6, g7));
            auto after = p;
            UndoInfo undo{};
            after.ApplyMove(best, &undo);
            REQUIRE(after.InCheck());
            CHECK(GetLegalMoves(after).empty());
        }
    }

    // Explicit opt-in diagnostics. These assert the desired invariant rather
    // than blessing the current defect; run with '[TTKnownIssue]' to reproduce.
    TEST_CASE("A freshly cleared table must not claim a hit for key zero", "[.][TTKnownIssue]")
    {
        TranspositionTable table(1024 * 1024);
        bool hit;
        table.GetEntry(ZobristHash(0), hit);
        REQUIRE_FALSE(hit);
    }

    TEST_CASE("A validated TT probe must not read a different position after slot replacement", "[.][TTKnownIssue]")
    {
        // Replay a possible worker schedule sequentially. This witnesses a
        // stale hit without introducing an actual racy test or testing timing.
        TranspositionTable table(1024 * 1024);
        const ZobristHash a(0x1111000012345678ULL), b(0x2222000012345678ULL);
        REQUIRE(table.HashToIndex(a.Hash) == table.HashToIndex(b.Hash));
        bool hit;
        table.GetEntry(a, hit)->Update(a, CreateMove(g1, f3), 4, BOUND_EXACT, 123, 12);
        const auto* reader = table.GetEntry(a, hit);
        REQUIRE(hit);
        const auto readMove = reader->GetMove();
        table.GetEntry(b, hit)->Update(b, CreateMove(b8, c6), 9, BOUND_EXACT, -456, -45);
        REQUIRE(readMove == CreateMove(g1, f3));
        CHECK(reader->GetValue() == 123);
    }
}
