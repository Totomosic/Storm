#define CATCH_CONFIG_MAIN
#include "SearchConstants.h"
#include "SearchThread.h"
#include "catch_amalgamated.hpp"
#include "Storm.h"
#include "MoveSelection.h"
#include <memory>

namespace Test
{

    using namespace Storm;

    TEST_CASE("Every evaluated king zone is a full on-board 3x3 rectangle", "[Evaluation][KingZone]")
    {
        Init();
        // Build the expected rectangle from file/rank bounds, independently
        // of the king attack table. This covers both colours and all edges.
        for (SquareIndex king = a1; king < SQUARE_MAX; ++king)
        {
            const int left = std::clamp(int(FileOf(king)) - 1, 0, 5);
            const int bottom = std::clamp(int(RankOf(king)) - 1, 0, 5);
            BitBoard expected = ZERO_BB;
            for (int df = 0; df < 3; ++df)
                for (int dr = 0; dr < 3; ++dr)
                    expected |= CreateSquare(File(left + df), Rank(bottom + dr));
            CAPTURE(int(king));
            REQUIRE(GetKingAttackZone(king) == expected);
        }
        REQUIRE((GetKingAttackZone(b1) & b2));
        REQUIRE((GetKingAttackZone(g8) & g7));
    }

    TEST_CASE("A transposition prefetch does not replace or create entries", "[Transposition]")
    {
        const ZobristHash key(0x12345678);
        const ZobristHash collision(key.Hash ^ (uint64_t(1) << 40));
        TranspositionTable unused(0);
        unused.Prefetch(key);

        TranspositionTable table(1024 * 1024);
        bool hit;
        auto* entry = table.GetEntry(key, hit);
        REQUIRE_FALSE(hit);
        entry->Update(key, CreateMove(a1, a2), 4, BOUND_EXACT, 87, 12);
        table.Prefetch(collision);
        table.Prefetch(key);
        REQUIRE(table.GetEntry(key, hit) == entry);
        REQUIRE(hit);
        REQUIRE(entry->GetValue() == 87);
        REQUIRE(entry->GetStaticEvaluation() == 12);
        REQUIRE(table.GetEntry(collision, hit) == entry);
        REQUIRE_FALSE(hit);
    }

    TEST_CASE("Continuation history learns without changing the bonus", "[SearchHistory]")
    {
        Init();
        const Position position = CreateStartingPosition();
        const Move move = CreateMove(e2, e4);
        const int index = position.GetPieceOnSquare(e2) * SQUARE_MAX + e4;
        auto tables = std::make_unique<SearchTables>();
        int16_t* first = tables->CounterMoveHistory[1][a1];
        int16_t* second = tables->CounterMoveHistory[2][a1];
        int16_t* history[MaxCmhPly] = {first, second};

        AddToHistory(position, nullptr, history, tables.get(), move, 1024);
        REQUIRE(first[index] == 1024);
        REQUIRE(second[index] == 1024);
        REQUIRE(tables->History[COLOR_WHITE][e2][e4] == 1024);

        first[index] = 4096;
        second[index] = -4096;
        AddToHistory(position, nullptr, history, tables.get(), move, -1024);
        REQUIRE(first[index] == 2560);
        REQUIRE(second[index] == -4608);
        REQUIRE(tables->History[COLOR_WHITE][e2][e4] == -128);

        history[0] = nullptr;
        AddToHistory(position, nullptr, history, tables.get(), move, 2048);
        REQUIRE(first[index] == 2560);
        REQUIRE(second[index] == -1408);
        REQUIRE(second[index + 1] == 0);
    }

    TEST_CASE("Bishop and knight conversion drives the bare king toward the bishop colour", "[Evaluation]")
    {
        Init();
        // Compare the winning king's EG component to the same two kings
        // plus bishop but without the knight. No pawn confinement is possible.
        const auto term = [](const char* fen, Color c) {
            return EvaluateDetailed(CreatePositionFromFEN(fen)).KingSafety[c][ENDGAME];
        };
        const auto good = term("7k/8/8/2KN4/1B6/8/8/8 w - - 0 1", COLOR_WHITE) -
                        term("7k/8/8/2K5/1B6/8/8/8 w - - 0 1", COLOR_WHITE);
        const auto bad = term("k7/8/8/2KN4/1B6/8/8/8 w - - 0 1", COLOR_WHITE) -
                       term("k7/8/8/2K5/1B6/8/8/8 w - - 0 1", COLOR_WHITE);
        REQUIRE(good > bad);
        const auto mirror = term("8/8/8/1b6/2kn4/8/8/7K b - - 0 1", COLOR_BLACK) -
                          term("8/8/8/1b6/2k5/8/8/7K b - - 0 1", COLOR_BLACK);
        REQUIRE(mirror == good);
    }

    TEST_CASE("Classical static scores stay outside the mate band after promotions", "[Evaluation]")
    {
        Init();
        auto p = CreatePositionFromFEN("8/1RB5/N1Q2N2/R5R1/3k3Q/N4K1B/8/B6Q b - - 0 1");
        const auto result = EvaluateDetailed(p);
        REQUIRE(result.GetStageTotal<MIDGAME>() > 32767);
        REQUIRE(Evaluate(p) == MatedIn(MAX_PLY) + 1);
        REQUIRE_FALSE(IsMateScore(Evaluate(p)));

        // Apply the halfmove scale before clamping. Normal low evals and
        // search mate encodings are unaffected; prolonged nonplay is neutral.
        p.HalfTurnsSinceCaptureOrPush = 50;
        REQUIRE(Evaluate(p) == (result.Result(COLOR_BLACK) * 3 / 4) / 2);
        p.HalfTurnsSinceCaptureOrPush = 100;
        REQUIRE(Evaluate(p) == VALUE_DRAW);
        REQUIRE(IsMateScore(MatedIn(10)));
    }

    TEST_CASE("Bishop pair conversion prefers edges and a nearby attacking king", "[Evaluation]")
    {
        Init();
        const auto term = [](const char* fen, Color side) {
            return EvaluateDetailed(CreatePositionFromFEN(fen)).KingSafety[side][ENDGAME];
        };
        const auto corner = term("k7/8/8/8/8/2BB4/2K5/8 b - - 0 1", COLOR_WHITE) -
                            term("k7/8/8/8/8/2B5/2K5/8 b - - 0 1", COLOR_WHITE);
        const auto central = term("8/8/8/4k3/8/2BB4/2K5/8 b - - 0 1", COLOR_WHITE) -
                             term("8/8/8/4k3/8/2B5/2K5/8 b - - 0 1", COLOR_WHITE);
        const auto nearby = term("k7/8/2K5/8/8/2BB4/8/8 b - - 0 1", COLOR_WHITE) -
                            term("k7/8/2K5/8/8/2B5/8/8 b - - 0 1", COLOR_WHITE);
        const auto mirrored = term("8/2k5/2bb4/8/8/8/8/K7 w - - 0 1", COLOR_BLACK) -
                              term("8/2k5/2b5/8/8/8/8/K7 w - - 0 1", COLOR_BLACK);
        REQUIRE(corner > central);
        REQUIRE(nearby > corner);
        REQUIRE(mirrored == corner);
        REQUIRE(term("k7/8/8/8/8/2B5/2K2B2/8 b - - 0 1", COLOR_WHITE) ==
                term("k7/8/8/8/8/2B5/2K5/8 b - - 0 1", COLOR_WHITE));
    }

    TEST_CASE("ZobristHash", "[Hash]")
    {
        Init();
        ZobristHash hash;
        hash.SetFromPosition(CreateStartingPosition());

        uint64_t startingHash = hash.Hash;
        uint64_t currentHash = startingHash;

        hash.AddCastleKingside(COLOR_WHITE);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveCastleKingside(COLOR_WHITE);
        REQUIRE(hash.Hash == currentHash);

        hash.AddCastleKingside(COLOR_BLACK);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveCastleKingside(COLOR_BLACK);
        REQUIRE(hash.Hash == currentHash);

        hash.AddCastleQueenside(COLOR_WHITE);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveCastleQueenside(COLOR_WHITE);
        REQUIRE(hash.Hash == currentHash);

        hash.AddCastleQueenside(COLOR_BLACK);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveCastleQueenside(COLOR_BLACK);
        REQUIRE(hash.Hash == currentHash);

        hash.AddEnPassant(FILE_A);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveEnPassant(FILE_A);
        REQUIRE(hash.Hash == currentHash);

        hash.AddEnPassant(FILE_B);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveEnPassant(FILE_B);
        REQUIRE(hash.Hash == currentHash);

        hash.AddEnPassant(FILE_C);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveEnPassant(FILE_C);
        REQUIRE(hash.Hash == currentHash);

        hash.AddEnPassant(FILE_D);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveEnPassant(FILE_D);
        REQUIRE(hash.Hash == currentHash);

        hash.AddEnPassant(FILE_E);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveEnPassant(FILE_E);
        REQUIRE(hash.Hash == currentHash);

        hash.AddEnPassant(FILE_F);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveEnPassant(FILE_F);
        REQUIRE(hash.Hash == currentHash);

        hash.AddEnPassant(FILE_G);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveEnPassant(FILE_G);
        REQUIRE(hash.Hash == currentHash);

        hash.AddEnPassant(FILE_H);
        REQUIRE(hash.Hash != currentHash);
        hash.RemoveEnPassant(FILE_H);
        REQUIRE(hash.Hash == currentHash);
    }

    TEST_CASE("Perft", "[Perft]")
    {
        Init();
        Position position = CreateStartingPosition();
        Search search;

        size_t checks = 0;

        REQUIRE(search.Perft(position, 1) == 20);
        REQUIRE(search.Perft(position, 2) == 400);
        REQUIRE(search.Perft(position, 3) == 8902);
        REQUIRE(search.Perft(position, 4) == 197281);
        REQUIRE(search.Perft(position, 5) == 4865609);
        REQUIRE(search.Perft(position, 6) == 119060324);

        position = CreatePositionFromFEN("r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq -");

        REQUIRE(search.Perft(position, 1) == 48);
        REQUIRE(search.Perft(position, 2) == 2039);
        REQUIRE(search.Perft(position, 3) == 97862);
        REQUIRE(search.Perft(position, 4) == 4085603);
        REQUIRE(search.Perft(position, 5) == 193690690);

        position = CreatePositionFromFEN("8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - -");

        REQUIRE(search.Perft(position, 1) == 14);
        REQUIRE(search.Perft(position, 2) == 191);
        REQUIRE(search.Perft(position, 3) == 2812);
        REQUIRE(search.Perft(position, 4) == 43238);
        REQUIRE(search.Perft(position, 5) == 674624);
        REQUIRE(search.Perft(position, 6) == 11030083);

        position = CreatePositionFromFEN("r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1");

        REQUIRE(search.Perft(position, 1) == 6);
        REQUIRE(search.Perft(position, 2) == 264);
        REQUIRE(search.Perft(position, 3) == 9467);
        REQUIRE(search.Perft(position, 4) == 422333);
        REQUIRE(search.Perft(position, 5) == 15833292);

        position = CreatePositionFromFEN("rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8");

        REQUIRE(search.Perft(position, 1) == 44);
        REQUIRE(search.Perft(position, 2) == 1486);
        REQUIRE(search.Perft(position, 3) == 62379);
        REQUIRE(search.Perft(position, 4) == 2103487);
        REQUIRE(search.Perft(position, 5) == 89941194);

        position = CreatePositionFromFEN("r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10");

        REQUIRE(search.Perft(position, 1) == 46);
        REQUIRE(search.Perft(position, 2) == 2079);
        REQUIRE(search.Perft(position, 3) == 89890);
        REQUIRE(search.Perft(position, 4) == 3894594);
        REQUIRE(search.Perft(position, 5) == 164075551);

        // From Stockfish
        position = CreatePositionFromFEN("r3k2r/p1ppqpb1/bn2pnp1/3PN3/1p2P3/2N2Q1p/PPPBBPPP/R3K2R w KQkq -");
        REQUIRE(search.Perft(position, 5) == 193690690);

        position = CreatePositionFromFEN("8/2p5/3p4/KP5r/1R3p1k/8/4P1P1/8 w - -");
        REQUIRE(search.Perft(position, 6) == 11030083);

        position = CreatePositionFromFEN("r3k2r/Pppp1ppp/1b3nbN/nP6/BBP1P3/q4N2/Pp1P2PP/R2Q1RK1 w kq - 0 1");
        REQUIRE(search.Perft(position, 5) == 15833292);

        position = CreatePositionFromFEN("rnbq1k1r/pp1Pbppp/2p5/8/2B5/8/PPP1NnPP/RNBQK2R w KQ - 1 8");
        REQUIRE(search.Perft(position, 5) == 89941194);

        position = CreatePositionFromFEN("r4rk1/1pp1qppp/p1np1n2/2b1p1B1/2B1P1b1/P1NP1N2/1PP1QPPP/R4RK1 w - - 0 10");
        REQUIRE(search.Perft(position, 5) == 164075551);

        position = CreatePositionFromFEN("r2q1rk1/pP1p2pp/Q4n2/bbp1p3/Np6/1B3NBn/pPPP1PPP/R3K2R b KQ -");
        REQUIRE(search.Perft(position, 6) == 706045033);
    }

    TEST_CASE("Classical king confinement", "[Evaluation]")
    {
        Init();

        struct Fixture
        {
            const char* Name;
            const char* WhiteKingFEN;
            const char* BlackKingFEN;
            ValueType BaseWhiteMG;
            ValueType BaseWhiteEG;
            ValueType BaseBlackMG;
            ValueType BaseBlackEG;
            ValueType Penalty;
        };

        // Golden shelter/danger components, independent of the tunable king PSQT.
        // These are the pre-tuning goldens minus the old king-square weights.
        // The confinement penalty and colour symmetry remain exact expectations.
        const Fixture fixtures[] = {
            {"opening",
              "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
              "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR b KQkq - 0 1",
              51, 0, 51, 0, 0},
            {"rook_cramp",
              "k7/8/8/8/8/5p2/3r1P1P/6K1 w - - 0 1",
              "6k1/3R1p1p/5P2/8/8/8/8/K7 b - - 0 1",
              17, 0, -24, 0, 8},
            {"inactive_rook",
              "kr6/8/8/8/8/5p2/5P1P/6K1 w - - 0 1",
              "6k1/5p1p/5P2/8/8/8/8/KR6 b - - 0 1",
              17, 0, -24, 0, 0},
            {"blocked_rook",
              "k7/8/8/8/8/5p2/3rPP1P/6K1 w - - 0 1",
              "6k1/3Rpp1p/5P2/8/8/8/8/K7 b - - 0 1",
              17, 0, -24, 0, 0},
            {"pawn_only",
              "k7/8/8/8/8/5p2/5P1P/6K1 w - - 0 1",
              "6k1/5p1p/5P2/8/8/8/8/K7 b - - 0 1",
              17, 0, -24, 0, 0},
            // The black rook attacks g2, the inward centre of the g1 king zone.
            {"rook_overlap",
              "k7/8/8/8/8/5p2/3r3P/6K1 w - - 0 1",
              "6k1/3R3p/5P2/8/8/8/8/K7 b - - 0 1",
              -99, 0, -24, 0, 0},
            {"vacated_xray",
              "k7/8/8/8/8/7p/1r3K2/8 w - - 0 1",
              "8/1R3k2/7P/8/8/8/8/K7 b - - 0 1",
              -37, 0, -24, 0, 0},
            {"bishop_cramp",
              "k7/8/8/8/3b4/5p2/5P1P/6K1 w - - 0 1",
              "6k1/5p1p/5P2/3B4/8/8/8/K7 b - - 0 1",
              17, 0, -24, 0, 8},
            {"mobile_king",
              "k7/8/8/3p4/8/2K5/7r/8 w - - 0 1",
              "8/7R/2k5/8/3P4/8/8/K7 b - - 0 1",
              -42, 0, -24, 0, 0},
            {"queen_present",
              "kq6/8/8/8/8/5p2/3r1P1P/6K1 w - - 0 1",
              "6k1/3R1p1p/5P2/8/8/8/8/KQ6 b - - 0 1",
              -320, -42, -24, 0, 8},
            {"cap",
              "k7/8/8/8/8/2pbp1p1/4P3/1r2K3 w - - 0 1",
              "1R2k3/4p3/2PBP1P1/8/8/8/8/K7 b - - 0 1",
              -34, 0, 31, 0, 64},
            {"pinned_rook",
              "3k4/8/8/8/8/5p2/3r1P1P/3R2K1 w - - 0 1",
              "3r2k1/3R1p1p/5P2/8/8/8/8/3K4 b - - 0 1",
              17, 0, -22, 0, 0},
            {"pinned_bishop_overlap",
              "7k/8/8/8/8/5p1b/3r1P2/6KR w - - 0 1",
              "6kr/3R1p2/5P1B/8/8/8/8/7K b - - 0 1",
              -7, 0, -25, 0, 0},
            {"king_steps_away",
              "k7/8/8/8/8/5p2/3r1P1P/7K b - - 1 1",
              "7k/3R1p1p/5P2/8/8/8/8/K7 w - - 1 1",
              17, 0, -24, 0, 0},
        };

        for (const auto& f : fixtures)
        {
            CAPTURE(f.Name);
            const auto position = CreatePositionFromFEN(f.WhiteKingFEN);
            const auto whiteKing = position.GetKingSquare(COLOR_WHITE), blackKing = position.GetKingSquare(COLOR_BLACK);
            const auto white = EvaluateDetailed(position);
            const auto black = EvaluateDetailed(CreatePositionFromFEN(f.BlackKingFEN));
            REQUIRE(white.KingSafety[COLOR_WHITE][MIDGAME] == (GetPieceSquareValue<COLOR_WHITE, PIECE_KING, MIDGAME>(whiteKing) + f.BaseWhiteMG) - f.Penalty * 3 / 4);
            REQUIRE(white.KingSafety[COLOR_WHITE][ENDGAME] == (GetPieceSquareValue<COLOR_WHITE, PIECE_KING, ENDGAME>(whiteKing) + f.BaseWhiteEG) - f.Penalty);
            REQUIRE(white.KingSafety[COLOR_BLACK][MIDGAME] == (GetPieceSquareValue<COLOR_BLACK, PIECE_KING, MIDGAME>(blackKing) + f.BaseBlackMG));
            REQUIRE(white.KingSafety[COLOR_BLACK][ENDGAME] == (GetPieceSquareValue<COLOR_BLACK, PIECE_KING, ENDGAME>(blackKing) + f.BaseBlackEG));
            REQUIRE(black.KingSafety[COLOR_BLACK][MIDGAME] == white.KingSafety[COLOR_WHITE][MIDGAME]);
            REQUIRE(black.KingSafety[COLOR_BLACK][ENDGAME] == white.KingSafety[COLOR_WHITE][ENDGAME]);
            REQUIRE(black.KingSafety[COLOR_WHITE][MIDGAME] == white.KingSafety[COLOR_BLACK][MIDGAME]);
            REQUIRE(black.KingSafety[COLOR_WHITE][ENDGAME] == white.KingSafety[COLOR_BLACK][ENDGAME]);
        }
    }

    TEST_CASE("Transposition", "[Transposition]")
    {
        Init();
        TranspositionTable tt;

        Position position = CreateStartingPosition();

        TranspositionTableEntry tte{};
        tte.Update(position.Hash, MOVE_NONE, 10, BOUND_UPPER, 160, -50);

        REQUIRE(tte.GetHash() == position.Hash);
        REQUIRE(tte.GetMove() == MOVE_NONE);
        REQUIRE(tte.GetDepth() == 10);
        REQUIRE(tte.GetValue() == 160);
        REQUIRE(tte.GetBound() == BOUND_UPPER);
        REQUIRE(tte.GetStaticEvaluation() == -50);

        bool found;
        TranspositionTableEntry* entry = tt.GetEntry(position.Hash, found);
        REQUIRE(!found);
        *entry = tte;
        TranspositionTableEntry* newEntry = tt.GetEntry(position.Hash, found);
        REQUIRE(newEntry == entry);
        REQUIRE(found);
        REQUIRE(newEntry->GetHash() == position.Hash);
        REQUIRE(newEntry->GetMove() == MOVE_NONE);
        REQUIRE(newEntry->GetDepth() == 10);
        REQUIRE(newEntry->GetValue() == 160);
        REQUIRE(newEntry->GetBound() == BOUND_UPPER);

        tte.Update(position.Hash, MOVE_NONE, 0, BOUND_EXACT, -23, 10);
        REQUIRE(tte.GetHash() == position.Hash);
        REQUIRE(tte.GetMove() == MOVE_NONE);
        REQUIRE(tte.GetDepth() == 0);
        REQUIRE(tte.GetValue() == -23);
        REQUIRE(tte.GetBound() == BOUND_EXACT);
        REQUIRE(tte.GetStaticEvaluation() == 10);

        Move move = CreateMove(e2, e4);

        tte.Update(position.Hash, move, 5, BOUND_EXACT, VALUE_MATE - 10, -2000);
        REQUIRE(tte.GetHash() == position.Hash);
        REQUIRE(tte.GetMove() == move);
        REQUIRE(tte.GetDepth() == 5);
        REQUIRE(tte.GetValue() == VALUE_MATE - 10);
        REQUIRE(tte.GetBound() == BOUND_EXACT);
        REQUIRE(tte.GetStaticEvaluation() == -2000);
    }

    TEST_CASE("Transposition clock is separate from repetition", "[Transposition]")
    {
        Init();
        Position position = CreateStartingPosition();
        const ZobristHash repetition = position.Hash;
        const ZobristHash transposition = position.GetTranspositionHash();
        StateInfo states[4];
        UndoInfo undo[4];
        const Move cycle[] = {CreateMove(g1, f3), CreateMove(g8, f6), CreateMove(f3, g1), CreateMove(f6, g8)};
        for (int i = 0; i < 4; ++i)
            position.ApplyMove(cycle[i], states[i], &undo[i]);

        REQUIRE(position.HalfTurnsSinceCaptureOrPush == 4);
        REQUIRE(position.Hash == repetition);
        REQUIRE(position.GetTranspositionHash() != transposition);

        TranspositionTable table;
        bool hit;
        table.GetEntry(transposition, hit)->Update(transposition, cycle[0], 4, BOUND_EXACT, 100, 50);
        table.GetEntry(position.GetTranspositionHash(), hit);
        REQUIRE_FALSE(hit);

        for (int i = 3; i >= 0; --i)
            position.UndoMove(cycle[i], undo[i]);
        REQUIRE(position.HalfTurnsSinceCaptureOrPush == 0);
        REQUIRE(position.Hash == repetition);
        REQUIRE(position.GetTranspositionHash() == transposition);
        table.GetEntry(position.GetTranspositionHash(), hit);
        REQUIRE(hit);
    }

    TEST_CASE("Checks", "[Check]")
    {
        Init();
        Position position = CreatePositionFromFEN("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1");

        REQUIRE(position.InCheck() == false);

        position = CreatePositionFromFEN("rnbqkbnr/ppppQppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1");

        REQUIRE(position.InCheck() == false);

        position = CreatePositionFromFEN("rnbqkbnr/ppppQppp/8/8/8/8/PPPPrPPP/RNBQKBNR w KQkq - 0 1");

        REQUIRE(position.InCheck() == true);

        position = CreatePositionFromFEN("rnbqkbnr/pppppppp/8/1B6/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 1");

        REQUIRE(position.InCheck() == false);

        UndoInfo undo;
        StateInfo st;
        Move move = UCI::CreateMoveFromString(position, "b5d7");
        position.ApplyMove(move, st, &undo);

        REQUIRE(position.InCheck() == true);
    }

    TEST_CASE("MoveGeneration", "[MOVEGEN]")
    {
        Init();

        for (const std::string& fen : {
               "rnbqkbnr/ppp2ppp/3p4/1B2p3/3PP3/8/PPP2PPP/RNBQK1NR b KQkq - 1 3",
               "1k1r4/1bp1qp2/Rp2p2p/4P3/1P1P4/Q2B2r1/1P3P1P/R5K1 w - - 0 27",
               "Rk1r4/1b2qp2/1pp1p2p/4P3/1P1P4/Q2B2P1/1P3P2/R5K1 b - - 1 28",
               "8/R1k2p2/1pp1p2p/1P2P3/3P4/6P1/1P3P2/6K1 b - - 0 34",
               "1k2Q3/8/1p1R4/7p/1p1P4/6P1/1P3P2/6K1 b - - 0 41",
               "8/1k1Q4/1p1R4/7p/1p1P4/6P1/1P3P2/6K1 b - - 2 42",
               "k2Q4/8/1p1R4/7p/1p1P4/6P1/1P3P2/6K1 b - - 4 43",
               "8/1k2Q3/1p1R4/7p/1p1P4/6P1/1P3P2/6K1 b - - 6 44",
               "8/8/kp1R4/7p/1p1P4/6P1/1P2QP2/6K1 b - - 8 45",
               "8/8/1p6/k2R3p/1p1P4/6P1/1P2QP2/6K1 b - - 10 46",
               "8/8/8/kQ1R3p/1p1P4/6P1/1P3P2/6K1 b - - 0 47",
             })
        {
            Position position = CreatePositionFromFEN(fen);
            Move moves[MAX_MOVES];
            MoveList list(moves);
            list.FillLegal<ALL>(position);

            Move qMoves[MAX_MOVES];
            MoveList qList(qMoves);

            if (position.ColorToMove == COLOR_WHITE)
                qList.Fill(GenerateAll<COLOR_WHITE, EVASIONS>(position, qList.GetStart()));
            else
                qList.Fill(GenerateAll<COLOR_BLACK, EVASIONS>(position, qList.GetStart()));

            for (Move mv : list)
            {
                REQUIRE(std::find(qList.begin(), qList.end(), mv) != qList.end());
            }
        }
    }

    TEST_CASE("SEE", "[SEE]")
    {
        Init();

        UndoInfo undo;
        StateInfo info;
        Position position = CreateStartingPosition();
        position.Reset(&info);
        position.ApplyMove(CreateMove(e2, e4), info, &undo);
        position.ApplyMove(CreateMove(a7, a6), info, &undo);

        REQUIRE(!position.SeeGE(CreateMove(f1, a6)));
    }

    /*TEST_CASE("Mirror", "[Evaluation]")
	{
		Init();

		for (const std::string& fen : {
				"r3qb2/2n2R1p/1p6/p2kBQ2/8/8/PPP2PRP/6K1 w - - 7 51",
				"r4b2/2R4p/1p6/p2kqQ2/8/8/PPP2PRP/6K1 w - - 0 52",
				"r1b2rk1/ppp2qpp/4p3/2P1Pn2/2Q5/3BP2R/PP4P1/R3K1N1 b Q - 6 21",
				"r4rk1/pppb1qpp/4p3/2P1Pn2/2Q1B3/4P2R/PP4P1/R3K1N1 b Q - 8 22",
				"rnb1kbnr/p1ppqp1p/1p2p1p1/4P3/3P4/3B1N2/PPP2PPP/RNBQK2R w KQkq - 1 6",
				"rn2kbnr/pbppqp1p/1p2p1p1/4P3/3P4/3B1N2/PPP2PPP/RNBQ1K1R w kq - 3 7",
				"rnb1kbnr/p1ppqp1p/1p2p1p1/4P3/3P4/3B1N2/PPP2PPP/RNBQ1K1R b kq - 2 6",
				"1k1r4/pp1b1R2/3q2pp/4p3/2B5/4Q3/PPP2B2/2K5 b - -",
				"3r1k2/4npp1/1ppr3p/p6P/P2PPPP1/1NR5/5K2/2R5 w - -",
				"2q1rr1k/3bbnnp/p2p1pp1/2pPp3/PpP1P1P1/1P2BNNP/2BQ1PRK/7R b - -",
				"rnbqkb1r/p3pppp/1p6/2ppP3/3N4/2P5/PPP1QPPP/R1B1KB1R w KQkq -",
				"r1b2rk1/2q1b1pp/p2ppn2/1p6/3QP3/1BN1B3/PPP3PP/R4RK1 w - -",
				"2r3k1/pppR1pp1/4p3/4P1P1/5P2/1P4K1/P1P5/8 w - -",
				"1nk1r1r1/pp2n1pp/4p3/q2pPp1N/b1pP1P2/B1P2R2/2P1B1PP/R2Q2K1 w - -",
				"4b3/p3kp2/6p1/3pP2p/2pP1P2/4K1P1/P3N2P/8 w - -",
				"2kr1bnr/pbpq4/2n1pp2/3p3p/3P1P1B/2N2N1Q/PPP3PP/2KR1B1R w - -",
				"3rr1k1/pp3pp1/1qn2np1/8/3p4/PP1R1P2/2P1NQPP/R1B3K1 b - -",
				"2r1nrk1/p2q1ppp/bp1p4/n1pPp3/P1P1P3/2PBB1N1/4QPPP/R4RK1 w - -",
				"r3r1k1/ppqb1ppp/8/4p1NQ/8/2P5/PP3PPP/R3R1K1 b - -",
				"r2q1rk1/4bppp/p2p4/2pP4/3pP3/3Q4/PP1B1PPP/R3R1K1 w - -",
				"rnb2r1k/pp2p2p/2pp2p1/q2P1p2/8/1Pb2NP1/PB2PPBP/R2Q1RK1 w - -",
				"2r3k1/1p2q1pp/2b1pr2/p1pp4/6Q1/1P1PP1R1/P1PN2PP/5RK1 w - -",
				"r1bqkb1r/4npp1/p1p4p/1p1pP1B1/8/1B6/PPPN1PPP/R2Q1RK1 w kq -",
				"r2q1rk1/1ppnbppp/p2p1nb1/3Pp3/2P1P1P1/2N2N1P/PPB1QP2/R1B2RK1 b - -",
				"r1bq1rk1/pp2ppbp/2np2p1/2n5/P3PP2/N1P2N2/1PB3PP/R1B1QRK1 b - -",
				"3rr3/2pq2pk/p2p1pnp/8/2QBPP2/1P6/P5PP/4RRK1 b - -",
				"r4k2/pb2bp1r/1p1qp2p/3pNp2/3P1P2/2N3P1/PPP1Q2P/2KRR3 w - -",
				"3rn2k/ppb2rpp/2ppqp2/5N2/2P1P3/1P5Q/PB3PPP/3RR1K1 w - -",
				"2r2rk1/1bqnbpp1/1p1ppn1p/pP6/N1P1P3/P2B1N1P/1B2QPP1/R2R2K1 b - -",
				"r1bqk2r/pp2bppp/2p5/3pP3/P2Q1P2/2N1B3/1PP3PP/R4RK1 b kq -",
				"r2qnrnk/p2b2b1/1p1p2pp/2pPpp2/1PP1P3/PRNBB3/3QNPPP/5RK1 w - -",
				"2r1r1k1/ppp3p1/2N1p2p/2nqQ3/8/P7/1PPB1PPP/3RR1K1 b - - 0 23",
				"2r3k1/1pp1r1p1/p1q1R2p/1n6/3Q4/PPBR4/2P2PPP/6K1 w - - 1 31",
				"r5k1/2p1r1p1/p1p4p/8/R7/PP4BP/2P2PP1/6K1 b - - 6 36",
				"8/3kb3/1p1r4/p1p1Q3/2P4p/4P3/P4PP1/5K2 b - - 8 43",
				"4n3/1p1q1kp1/1Q3p2/8/p4B1r/P7/1PP2P2/4R1K1 w - - 0 35",
				"r1bqk2r/pppp1ppp/2n1p3/bB1nP3/3P4/2P2N2/PP3PPP/RNBQK2R w KQkq - 1 7",
				"2k5/ppp3pp/4Kp2/2p5/2rn1r2/8/P4PPP/2R5 w - - 2 33",
				"8/8/8/4Q2p/3PK3/2k3P1/8/8 w - - 5 68",
				"4r1k1/3nbppp/bqr2B2/p7/2p5/6P1/P2N1PBP/1R1QR1K1 b - - 0 1",
				"2r2knr/2P5/1R3pp1/p4p1p/3P1B2/5N2/PP1N1PPP/3QR1K1 w - - 0 20",
				"r3r3/1ppq1ppk/p6p/3pP2Q/2bPnB1N/6R1/P1P2PPP/6RK w - - 1 30",
				"8/3b1kb1/2p2p1p/p2p4/1p3RpN/4r3/PPP3PP/3R2K1 b - - 1 32",
			})
		{
			Position position = CreatePositionFromFEN(fen);
 
			ValueType eval = Evaluate(position, position.TeamToPlay);
			REQUIRE(eval == Evaluate(MirrorPosition(position), OtherTeam(position.TeamToPlay)));
		}
	}*/

    TEST_CASE("Classical pawn evaluation", "[Evaluation]")
    {
        Init();
        const auto whitePassers = EvaluateDetailed(CreatePositionFromFEN("7k/8/8/3P4/2P5/8/8/K7 w - - 0 1"));
        const auto blackPassers = EvaluateDetailed(CreatePositionFromFEN("k7/8/8/2p5/3p4/8/8/7K b - - 0 1"));
        REQUIRE(whitePassers.Pawns[COLOR_WHITE][MIDGAME] == blackPassers.Pawns[COLOR_BLACK][MIDGAME]);
        REQUIRE(whitePassers.Pawns[COLOR_WHITE][ENDGAME] == blackPassers.Pawns[COLOR_BLACK][ENDGAME]);

        // The white e2 pawn only threatens Nd4 via e3 when e3 is empty. Black's e5 pawn rules out passers.
        const auto blocked = EvaluateDetailed(CreatePositionFromFEN("7k/8/8/4p3/3n4/4R3/3PP3/4K3 w - - 0 1"));
        const auto unblocked = EvaluateDetailed(CreatePositionFromFEN("7k/8/8/4p3/3n4/R7/3PP3/4K3 w - - 0 1"));
        REQUIRE(unblocked.Pawns[COLOR_WHITE][MIDGAME] - blocked.Pawns[COLOR_WHITE][MIDGAME] ==
                ThreatByProtectedPushedPawn[MIDGAME]);
        REQUIRE(unblocked.Pawns[COLOR_WHITE][ENDGAME] - blocked.Pawns[COLOR_WHITE][ENDGAME] ==
                ThreatByProtectedPushedPawn[ENDGAME]);

        const auto kingNear = EvaluateDetailed(CreatePositionFromFEN("7k/8/8/2KP4/8/8/8/8 w - - 0 1"));
        const auto kingFar = EvaluateDetailed(CreatePositionFromFEN("7k/8/8/3P4/8/8/2K5/8 w - - 0 1"));
        REQUIRE(kingNear.Pawns[COLOR_WHITE][ENDGAME] > kingFar.Pawns[COLOR_WHITE][ENDGAME]);
        REQUIRE(kingNear.Pawns[COLOR_WHITE][MIDGAME] == kingFar.Pawns[COLOR_WHITE][MIDGAME]);

        auto start = CreateStartingPosition();
        REQUIRE(Evaluate(start) == Tempo * 3 / 4);
    }

    TEST_CASE("A full search only proves exact scores strictly inside the window", "[Search]")
    {
        REQUIRE(GetFullSearchBound(true, 17, 17, 34) == BOUND_UPPER);
        REQUIRE(GetFullSearchBound(true, 16, 17, 34) == BOUND_UPPER);
        REQUIRE(GetFullSearchBound(true, 18, 17, 34) == BOUND_EXACT);
        REQUIRE(GetFullSearchBound(true, 34, 17, 34) == BOUND_LOWER);
        REQUIRE(GetFullSearchBound(false, 17, 17, 18) == BOUND_UPPER);
        REQUIRE(GetFullSearchBound(false, 18, 17, 18) == BOUND_LOWER);
    }

    TEST_CASE("Late move reduction is defined at the legal table boundaries", "[Search]")
    {
        Init();
        REQUIRE(GetLmrReduction<false>(false, 0, 0) == 0);
        REQUIRE(GetLmrReduction<false>(false, 3, 2) == 2);
        const int finalReduction = GetLmrReduction<false>(false, MAX_PLY, MAX_MOVES);
        REQUIRE(finalReduction >= GetLmrReduction<false>(false, MAX_PLY - 1, MAX_MOVES - 1));
        REQUIRE(GetLmrReduction<false>(false, MAX_PLY + 1, MAX_MOVES + 1) == finalReduction);
    }

    TEST_CASE("A quiet move can receive all ordering bonuses", "[MoveOrdering]")
    {
        Init();
        const auto position = CreatePositionFromFEN("rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2");
        auto tables = std::make_unique<SearchTables>();
        SearchStack stack[3]{};
        stack[0].CurrentMove = CreateMove(e2, e4);
        stack[1].CurrentMove = CreateMove(e7, e5);
        stack[1].PreviousArrival = position.GetPieceOnSquare(e4);
        stack[2].PreviousArrival = position.GetPieceOnSquare(e5);
        stack[2].Ply = 2;
        const Move nf3 = CreateMove(g1, f3);
        stack[2].Killers[0] = nf3;
        int16_t* cmh[MaxCmhPly];
        SetCounterMoveHistoryPointer(cmh, &stack[2], &tables->CounterMoveHistory, 2);
        AddToHistory(position, &stack[2], cmh, tables.get(), nf3, GetHistoryValue(16));
        REQUIRE(GetHistoryScore(&stack[2], position, cmh, nf3, tables.get()) == 3 * MAX_HISTORY_SCORE);

        MoveSelector<ALL_MOVES> selector(position, &stack[2], MOVE_NONE, nf3, stack[2].Killers, tables.get());
        REQUIRE(selector.GetNextMove() == nf3);
    }

    TEST_CASE("A pinned slider may still recapture along its pin ray", "[StaticExchange]")
    {
        Init();
        struct Case
        {
            const char* Fen;
            const char* Offer;
            const char* Reply;
            bool ReplyLegal;
        };
        const Case cases[] = {
            {"4k3/8/8/4r3/2Q5/8/8/K3R3 w - - 0 1", "c4e4", "e5e4", true},
            {"4k3/8/8/4r3/2Q5/8/8/K3R3 w - - 0 1", "c4d5", "e5d5", false},
            {"7k/6b1/8/4B3/5Q2/8/8/K7 w - - 0 1", "f4f6", "g7f6", true},
        };
        for (const auto& c : cases)
        {
            CAPTURE(c.Fen, c.Offer, c.Reply);
            auto position = CreatePositionFromFEN(c.Fen);
            StateInfo root{}, child{};
            UndoInfo undo{};
            position.Reset(&root);
            const Move offer = UCI::CreateMoveFromString(position, c.Offer);
            REQUIRE(position.IsLegal(offer));
            const bool exchangeIsSafe = position.SeeGE(offer);
            position.ApplyMove(offer, child, &undo);
            const Move reply = UCI::CreateMoveFromString(position, c.Reply);
            REQUIRE(position.IsPseudoLegal(reply));
            REQUIRE(position.IsLegal(reply) == c.ReplyLegal);
            CHECK(exchangeIsSafe != c.ReplyLegal);
        }
    }

    TEST_CASE("En passant exchange uses the victim and opens recapture rays", "[EnPassantSearch]")
    {
        Init();
        struct Fixture
        {
            const char* Fen;
            const char* Uci;
            SquareIndex Victim;
            ValueType Gain;
        };
        const Fixture fixtures[] = {
            {"8/7k/8/3pP3/8/8/8/K7 w - d6 0 1", "e5d6", d5, PawnValueMg},
            {"3r4/7k/8/3pP3/8/8/8/K7 w - d6 0 1", "e5d6", d5, 0},
            {"8/7k/8/3pP3/3r4/8/8/K7 w - d6 0 1", "e5d6", d5, 0},
            {"k7/8/8/8/3Pp3/8/7K/8 b - d3 0 1", "e4d3", d4, PawnValueMg},
            {"k7/8/8/3R4/3Pp3/8/7K/8 b - d3 0 1", "e4d3", d4, 0},
        };
        for (const auto& fixture : fixtures)
        {
            CAPTURE(fixture.Fen);
            auto position = CreatePositionFromFEN(fixture.Fen);
            const Move move = UCI::CreateMoveFromString(position, fixture.Uci);
            REQUIRE(position.IsLegal(move));
            REQUIRE(position.IsEnpassant(move));
            REQUIRE(position.IsCapture(move));
            REQUIRE(position.GetCapturedPiece(move) == PIECE_PAWN);
            REQUIRE(position.SeeGE(move, fixture.Gain));
            REQUIRE_FALSE(position.SeeGE(move, fixture.Gain + 1));

            StateInfo root, child;
            UndoInfo undo;
            position.Reset(&root);
            const auto originalFen = GetFENFromPosition(position);
            const auto originalHash = position.Hash.Hash;
            position.ApplyMove(move, child, &undo);
            REQUIRE(position.GetPieceOnSquare(fixture.Victim) == COLOR_PIECE_NONE);
            REQUIRE(position.GetMovingPiece(CreateMove(GetToSquare(move), GetFromSquare(move))) == PIECE_PAWN);
            REQUIRE(position.HalfTurnsSinceCaptureOrPush == 0);
            position.UndoMove(move, undo);
            REQUIRE(GetFENFromPosition(position) == originalFen);
            REQUIRE(position.Hash.Hash == originalHash);
        }

        const auto pinned = CreatePositionFromFEN("7k/8/8/K2pP2r/8/8/8/8 w - d6 0 1");
        const Move pinnedCapture = CreateMove(e5, d6);
        REQUIRE(pinned.IsEnpassant(pinnedCapture));
        REQUIRE_FALSE(pinned.IsLegal(pinnedCapture));
        Move buffer[MAX_MOVES];
        MoveList legal(buffer);
        legal.FillLegal<ALL>(pinned);
        REQUIRE(std::find(legal.begin(), legal.end(), pinnedCapture) == legal.end());

        // With the correct pawn victim, PxP must rank above BxN.
        const auto ordering = CreatePositionFromFEN("7k/8/8/3pP3/8/2n5/1B6/K7 w - d6 0 1");
        MoveSelector<QUIESCENCE> selector(ordering);
        REQUIRE(selector.GetNextMove() == CreateMove(e5, d6));
        REQUIRE(selector.GetNextMove() == CreateMove(b2, c3));
    }

    TEST_CASE("PGN", "[FORMATTING]")
    {
        Init();
        Position position = CreatePositionFromFEN("r2q3k/p2P3p/1p3p2/3QP1r1/8/B7/P5PP/2R3K1 w - -");
        Move move = PGN::CreateMoveFromString(position, "Qxa8");
        REQUIRE(move != MOVE_NONE);
        REQUIRE(GetFromSquare(move) == d5);
        REQUIRE(GetToSquare(move) == a8);

        move = CreateMove(c1, c8);
        std::string format = PGN::FormatMove(move, position);
        REQUIRE(format == "Rc8");
    }


    TEST_CASE("Magic sliding attacks match ray walks for every relevant occupancy", "[SlidingAttacks]")
    {
        Init();
        constexpr int directions[8][2] = {{1, 0}, {-1, 0}, {0, 1}, {0, -1}, {1, 1}, {-1, 1}, {1, -1}, {-1, -1}};
        auto onBoard = [](int file, int rank) { return file >= 0 && file < 8 && rank >= 0 && rank < 8; };

        size_t tested = 0;
        for (int kind = 0; kind < 2; ++kind)
        {
            const bool rook = kind == 0;
            for (SquareIndex from = a1; from < SQUARE_MAX; ++from)
            {
                auto trace = [&](BitBoard occupied, bool includeEdges)
                {
                    BitBoard attacks = ZERO_BB;
                    for (int d = kind * 4; d < kind * 4 + 4; ++d)
                    {
                        const int df = directions[d][0], dr = directions[d][1];
                        int f = FileOf(from) + df, r = RankOf(from) + dr;
                        while (onBoard(f, r) && (includeEdges || onBoard(f + df, r + dr)))
                        {
                            const auto square = CreateSquare(File(f), Rank(r));
                            attacks |= square;
                            if (occupied & square)
                                break;
                            f += df;
                            r += dr;
                        }
                    }
                    return attacks;
                };
                auto lookup = [&](BitBoard occupied)
                {
                    return rook ? GetAttacks<PIECE_ROOK>(from, occupied) : GetAttacks<PIECE_BISHOP>(from, occupied);
                };
                const BitBoard mask = trace(ZERO_BB, false);
                // Build each subset by its integer index, independently of the production carry-rippler.
                const int count = 1 << Popcount(mask);
                for (int i = 0; i < count; ++i)
                {
                    BitBoard occupied = ZERO_BB, bits = mask;
                    for (int n = i; bits; n >>= 1)
                    {
                        const auto square = PopLeastSignificantBit(bits);
                        if (n & 1)
                            occupied |= square;
                    }
                    REQUIRE(lookup(occupied) == trace(occupied, true));
                    REQUIRE(lookup(occupied | ~mask) == trace(occupied | ~mask, true));
                    ++tested;
                }
            }
        }
        REQUIRE(tested == 107648);
    }
}
