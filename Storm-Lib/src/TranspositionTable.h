#pragma once
#include "EvalConstants.h"
#include <cstring>
#include "Move.h"
#include "ZobristHash.h"

#ifdef SWIG
#define STORM_API
#define ValueType int16_t
#endif

namespace Storm
{

    STORM_API enum EntryBound : uint8_t
    {
        BOUND_LOWER = 1 << 0,
        BOUND_UPPER = 1 << 1,
        BOUND_EXACT = BOUND_LOWER | BOUND_UPPER,
    };

    class STORM_API TranspositionTableEntry
    {
    private:
        ZobristHash m_Hash;
        struct Data
        {
            Move move;
            int8_t depth;
            EntryBound bound;
            uint16_t encodedScore;
            ValueType staticEval;
        };
        static_assert(sizeof(Data) == sizeof(uint64_t), "TT metadata must remain one word");
        // Copy one complete metadata word on replacement; memcpy keeps access to
        // the native-sized fields well-defined without a bit-field ABI dependency.
        uint64_t m_Word;
        inline Data Read() const
        {
            Data data;
            std::memcpy(&data, &m_Word, sizeof(data));
            return data;
        }

    public:
        inline ZobristHash GetHash() const { return m_Hash; }
        inline Move GetMove() const { return Read().move; }
        inline int GetDepth() const { return Read().depth; }
        inline EntryBound GetBound() const { return Read().bound; }
        inline ValueType GetValue() const { return int(Read().encodedScore) + VALUE_NONE; }
        inline ValueType GetStaticEvaluation() const { return Read().staticEval; }

        inline void Update(
          ZobristHash hash, Move move, int depth, EntryBound bound, ValueType value, ValueType staticEval)
        {
            STORM_ASSERT(value >= VALUE_NONE, "Invalid Value");
            if ((bound == BOUND_EXACT && GetBound() != BOUND_EXACT) || hash != m_Hash || depth * 2 >= GetDepth())
            {
                m_Hash = hash;
                const Data data{move, int8_t(depth), bound, uint16_t(value - VALUE_NONE), staticEval};
                std::memcpy(&m_Word, &data, sizeof(data));
            }
            else if (move != MOVE_NONE && GetMove() == MOVE_NONE)
            {
                auto data = Read();
                data.move = move;
                std::memcpy(&m_Word, &data, sizeof(data));
            }
        }
    };

    class STORM_API TranspositionTable
    {
    public:
        static constexpr size_t DEFAULT_TABLE_SIZE = 32 * 1024 * 1024;

    private:
        std::unique_ptr<TranspositionTableEntry[]> m_Entries;
        size_t m_Mask;
        size_t m_EntryCount;

    public:
        TranspositionTable(size_t bytes = DEFAULT_TABLE_SIZE);

        bool IsSameSize(size_t bytes) const;

        inline TranspositionTableEntry* GetEntry(const ZobristHash& hash, bool& found) const
        {
            TranspositionTableEntry* entry = &m_Entries[HashToIndex(hash.Hash)];
            found = entry->GetHash() == hash;
            return entry;
        }

        // A read-only hint; an absent table or an unsupported compiler is a no-op.
        inline void Prefetch(const ZobristHash& hash) const
        {
#if defined(__GNUC__) || defined(__clang__)
            if (m_Entries)
                __builtin_prefetch(&m_Entries[HashToIndex(hash.Hash)], 0, 1);
#else
            (void)hash;
#endif
        }

        inline size_t HashToIndex(uint64_t hash) const
        {
            // STORM_ASSERT((hash & m_Mask) < m_EntryCount, "Invalid index");
            STORM_ASSERT(((uint32_t)hash * (uint64_t)m_EntryCount) >> 32 < m_EntryCount, "Invalid Index");
            return ((uint32_t)hash * (uint64_t)m_EntryCount) >> 32;
            // return hash & m_Mask;
        }

        inline int HashFull() const
        {
            int used = 0;
            const int samples = 1000;
            for (int i = 0; i < samples; ++i)
            {
                if (m_Entries[i].GetMove() != MOVE_NONE)
                {
                    used++;
                }
            }
            return used / (samples / 1000);
        }

        void SetSize(size_t bytes);
        void Clear();

    private:
        size_t CalculateEntryCount(size_t bytes) const;
    };

}
