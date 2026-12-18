#include "Storm.h"

namespace Storm
{

    void Init(const std::string&)
    {
#ifndef EMSCRIPTEN
        Logger::Init();
#endif
        InitRays();
        InitAttacks();
        InitZobristHash();
        InitEvaluation();
        InitSearch();
    }

}
