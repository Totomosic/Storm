#pragma once
#include <mutex>

namespace Storm
{
    // Search reports from a worker thread while the CLI answers isready.
    // Hold this mutex across the whole line, not individual stream insertions.
    inline std::mutex UciOutputMutex;
}
