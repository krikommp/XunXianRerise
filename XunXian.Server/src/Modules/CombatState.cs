namespace Server;

public readonly record struct Impact(double At, long Target, long Skill, long Generation, ulong Token)
{
    internal bool Earlier(Impact other)
    {
        if (At != other.At) return At < other.At;
        if (Target != other.Target) return Target < other.Target;
        if (Skill != other.Skill) return Skill < other.Skill;
        return Generation < other.Generation;
    }
}

public static class CombatState
{
    // Bit zero represents serial 1. Exhaustion returns 0.
    public static byte Serial(byte cursor, ulong low, ulong high)
    {
        UInt128 used = low | ((UInt128)high << 64);
        UInt128 free = ~used & (((UInt128)1 << 100) - 1);
        if (free == 0) return 0;
        UInt128 after = free & (UInt128.MaxValue << (cursor % 100));
        return (byte)((int)UInt128.TrailingZeroCount(after == 0 ? free : after) + 1);
    }

    public static long Change(long current, long delta, bool percentage, bool exists, bool scene, int count)
    {
        if (!exists && (percentage || !scene || count >= 25)) return 0;
        if (!exists) current = 0;
        // The percentage product wraps at 32 bits before division toward zero.
        long change = percentage ? unchecked((int)current * (int)delta) / 100 : delta;
        if (change > 0 && current > long.MaxValue - change) return long.MaxValue;
        if (change < 0 && current < long.MinValue - change) return 1;
        return Math.Max(1L, current + change);
    }

    public static (int Index, bool Locked) Select(ReadOnlySpan<long> scores, int taunt, double expires, double now)
    {
        if (taunt >= 0 && taunt < scores.Length && expires > now) return (taunt, true);
        int best = 0;
        for (int i = 1; i < scores.Length; i++)
            if (scores[i] > scores[best]) best = i;
        return (best, false);
    }

    public static int SelectIndex(ReadOnlySpan<long> scores, int taunt, double expires, double now)
    {
        if (scores.IsEmpty) return -2;
        var (index, locked) = Select(scores, taunt, expires, now);
        return locked ? -1 : index;
    }

    public static double Finish(double now, bool contact, double end, double start, double recovery, double skip, double impact)
    {
        if (contact) return double.MaxNumber(now, end);
        return recovery != 0 ? double.MaxNumber(now, start + recovery - skip) : impact;
    }

    // The earliest field may be stale. A waiting field is encoded as ~index.
    public static int Field(ReadOnlySpan<double> times, double now, double before, double epsilon)
    {
        if (times.IsEmpty) return int.MinValue;
        int first = 0;
        for (int i = 1; i < times.Length; i++)
            if (times[i] < times[first]) first = i;
        double due = times[first];
        return due > now + epsilon || due + epsilon >= before ? ~first : first;
    }

    private static void Rise(Span<Impact> heap, int pos)
    {
        Impact item = heap[pos];
        while (pos > 0)
        {
            int parent = (pos - 1) / 2;
            if (!item.Earlier(heap[parent])) break;
            heap[pos] = heap[parent];
            pos = parent;
        }
        heap[pos] = item;
    }

    public static void RemoveFirst(Span<Impact> heap)
    {
        if (heap.Length <= 1) return;
        Impact last = heap[^1];
        Span<Impact> rest = heap[..^1];
        int pos = 0;
        while (pos < rest.Length / 2)
        {
            int child = pos * 2 + 1;
            // Preserve heapq's right-child preference on ties. Tokens never break ties.
            if (child + 1 < rest.Length && !rest[child].Earlier(rest[child + 1])) child++;
            rest[pos] = rest[child];
            pos = child;
        }
        rest[pos] = last;
        Rise(rest, pos);
    }

    // The caller appends before insertion and shrinks after removal.
    public static bool Heap(Span<Impact> items, bool remove)
    {
        if (items.IsEmpty) return false;
        if (remove) RemoveFirst(items);
        else Rise(items, items.Length - 1);
        return true;
    }
}
