#pragma once
#include "Types.h"
#include <atomic>
#include <chrono>
#include <limits>
#include <iostream>

#ifdef SWIG
#define STORM_API
#define ValueType int16_t
#endif

namespace Storm
{

    constexpr size_t MoveOverheadBufferMS = 100;

    class STORM_API TimeManager
    {
    private:
        int64_t m_Milliseconds = -1;

        std::chrono::steady_clock::time_point m_StartTime;
        std::chrono::steady_clock::time_point m_DepthStartTime;
        size_t m_MaxTime = 0;
        std::atomic<float> m_AllocatedTimeMultiplier{1.0f};

    public:
        TimeManager();

        inline size_t TotalElapsedMs() const
        {
            return std::chrono::duration_cast<std::chrono::milliseconds>(
              std::chrono::steady_clock::now() - m_StartTime)
              .count();
        }

        inline size_t ElapsedMs() const
        {
            return std::chrono::duration_cast<std::chrono::milliseconds>(
              std::chrono::steady_clock::now() - m_DepthStartTime)
              .count();
        }

        inline void SetOptimalTime(size_t milliseconds)
        {
            m_Milliseconds = int64_t(milliseconds);
        }

        inline void SetMaxTime(size_t milliseconds)
        {
            m_MaxTime = milliseconds;
        }

        inline void SetAllocatedTimeMultiplier(float multiplier)
        {
            m_AllocatedTimeMultiplier = multiplier;
        }

        inline void ClearTimeLimit()
        {
            m_Milliseconds = -1;
        }

        inline size_t GetMaxTime() const
        {
            return m_MaxTime;
        }

        void StartSearch();
        void StartNewDepth();

        inline bool IsSearchComplete() const
        {
            return RemainingAllocatedTime() <= 0;
        }

        inline int64_t RemainingAllocatedTime() const
        {
            if (m_Milliseconds < 0)
                return std::numeric_limits<int64_t>::max();
            const double adjusted = m_Milliseconds * double(m_AllocatedTimeMultiplier.load(std::memory_order_relaxed));
            return int64_t(std::min(adjusted, double(m_MaxTime))) - int64_t(TotalElapsedMs());
        }

    };

}
