#include "TimeManager.h"

namespace Storm
{

    TimeManager::TimeManager() = default;

    void TimeManager::StartSearch()
    {
        m_StartTime = std::chrono::steady_clock::now();
        m_AllocatedTimeMultiplier.store(1.0f, std::memory_order_relaxed);
    }

    void TimeManager::StartNewDepth()
    {
        m_DepthStartTime = std::chrono::steady_clock::now();
    }

}
