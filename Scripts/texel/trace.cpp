// Offline only: compile with STORM_TEXEL_TRACE. stdout is strictly JSON(L).
#include "Attacks.h"
#include "Evaluation.h"
#include "ZobristHash.h"
#include <algorithm>
#include <charconv>
#include <iostream>
#include <sstream>
#include <string>
#include <string_view>

using namespace Storm;

namespace
{
    void Schema()
    {
        const char* pieces[] = {"pawn", "knight", "bishop", "rook", "queen", "king"};
        std::cout << "{\"version\":1,\"features\":[";
        auto write = [](int id, const std::string& name, const std::string& stage, int value)
        {
#ifdef STORM_TEXEL_WEIGHTS_HEADER
            value = TexelCandidate::Weights[id];
#endif
            std::cout << (id ? "," : "") << "{\"id\":" << id << ",\"name\":\"" << name << "." << stage
                      << "\",\"stage\":\"" << stage << "\",\"default\":" << value << "}";
        };
        for (int s = 0; s < 2; ++s)
        {
            const std::string stage = s == MIDGAME ? "mg" : "eg";
            for (int p = 0; p < PIECE_COUNT; ++p)
                for (int table = 0; table < SQUARE_MAX; ++table)
                {
                    const auto sq = OppositeSquare(SquareIndex(table)); // white board coordinate
                    std::string name = std::string("psqt.") + pieces[p] + "." + char('a' + FileOf(sq)) + char('1' + RankOf(sq));
                    write(Texel::PsqtId(s, p, table), name, stage, PieceSquareTables[s][p][table]);
                }
            for (int n = 0; n < 4; ++n)
                for (int b = 0; b < Texel::MobilitySizes[n]; ++b)
                {
                    const int p = n + PIECE_KNIGHT - PIECE_START;
                    write(Texel::MobilityId(s, n, b), std::string("mobility.") + pieces[p] + "." + std::to_string(b),
                          stage, MobilityWeights[p][s] * (b - MobilityOffsets[p]));
                }
            write(Texel::PawnId(s, Texel::Isolated), "pawn.isolated", stage, IsolatedPawnValue[s]);
            write(Texel::PawnId(s, Texel::Doubled), "pawn.doubled", stage, DoubledPawnValue[s]);
            write(Texel::PawnId(s, Texel::SupportedNonpasser), "pawn.supported_nonpasser", stage, SupportedNonpasserValue[s]);
        }
        std::cout << "]}\n";
    }

    // Storm's internal parser expects a canonical, well-formed FEN. Reject malformed
    // input up front rather than letting a missing king or offboard pawn reach bit scans.
    bool ValidFen(const std::string& fen)
    {
        std::istringstream in(fen);
        std::string board, stm, castle, ep, hm, fm, extra;
        if (!(in >> board >> stm >> castle >> ep >> hm >> fm) || in >> extra ||
            fen != board + " " + stm + " " + castle + " " + ep + " " + hm + " " + fm) return false;
        int file = 0, rank = 7, kings[2]{}, pawns[2]{}, pieces[2]{};
        for (char c : board)
        {
            if (c == '/')
            {
                if (file != 8 || rank == 0) return false;
                file = 0;
                --rank;
            }
            else if (c >= '1' && c <= '8') file += c - '0';
            else
            {
                if (std::string_view("PNBRQKpnbrqk").find(c) == std::string_view::npos) return false;
                int side = c >= 'a';
                ++pieces[side];
                if (c == 'K' || c == 'k') ++kings[side];
                if (c == 'P' || c == 'p')
                {
                    if (!rank || rank == 7) return false;
                    ++pawns[side];
                }
                ++file;
            }
            if (file > 8) return false;
        }
        if (rank || file != 8 || kings[0] != 1 || kings[1] != 1 ||
            pawns[0] > 8 || pawns[1] > 8 || pieces[0] > 16 || pieces[1] > 16) return false;
        if (stm != "w" && stm != "b") return false;
        if (castle != "-")
            for (char c : castle)
                if (std::string_view("KQkq").find(c) == std::string_view::npos ||
                    std::count(castle.begin(), castle.end(), c) != 1) return false;
        if (ep != "-" && (ep.size() != 2 || ep[0] < 'a' || ep[0] > 'h' || ep[1] != (stm == "w" ? '6' : '3'))) return false;
        auto number = [](const std::string& str, int min) {
            int i{};
            auto r = std::from_chars(str.data(), str.data() + str.size(), i);
            return r.ec == std::errc{} && r.ptr == str.data() + str.size() && i >= min && i <= 1000000000;
        };
        return number(hm, 0) && number(fm, 1);
    }

    void Emit(const std::string& fen)
    {
        auto p = CreatePositionFromFEN(fen);
        const int stm = p.ColorToMove == COLOR_WHITE ? 1 : -1;
        const int cp = Evaluate(p) * stm; // actual score, not reconstructed from coefficients
        const auto& t = Texel::Current;
        std::cout << "{\"fen\":\"" << fen << "\",\"stage\":" << t.stage << ",\"stage_max\":" << GameStageMax
                  << ",\"initiative\":" << t.initiative << ",\"stm\":" << stm << ",\"time_scale\":" << t.timeScale
                  << ",\"tempo\":" << Tempo << ",\"limit\":" << t.limit << ",\"forced_draw\":"
                  << (t.forcedDraw ? "true" : "false") << ",\"totals\":[" << t.totals[0] << "," << t.totals[1]
                  << "," << t.totals[2] << "," << t.totals[3] << "],\"features\":[";
        bool first = true;
        for (int id = 0; id < Texel::Count; ++id)
        {
            const int* pair = t.coeff[id];
            if (!pair[0] && !pair[1]) continue;
            std::cout << (first ? "" : ",") << "[" << id << "," << pair[0] << "," << pair[1] << "]";
            first = false;
        }
        std::cout << "],\"white_cp\":" << cp << "}\n";
    }
}

int main(int argc, char** argv)
{
    std::ios::sync_with_stdio(false);
    std::cin.tie(nullptr);
    if (argc == 2 && std::string_view(argv[1]) == "--schema") { Schema(); return 0; }
    if (argc != 1) { std::cerr << "usage: storm-trace [--schema]\n"; return 2; }
    InitRays();
    InitAttacks();
    InitZobristHash();
    InitEvaluation();
    std::string fen;
    size_t row = 0;
    while (std::getline(std::cin, fen))
    {
        ++row;
        if (!fen.empty() && fen.back() == '\r') fen.pop_back();
        if (!ValidFen(fen)) { std::cerr << "invalid six-field FEN at input line " << row << '\n'; return 2; }
        Emit(fen);
        std::cout.flush(); // supports interactive request/response pipes as well as batches
    }
    return std::cin.bad() || !std::cout ? 1 : 0;
}
