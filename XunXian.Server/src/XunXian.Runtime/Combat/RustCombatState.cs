namespace XunXian.Runtime.Combat;

public readonly record struct ImpactKey(double At, long Target, long SkillId, long Generation) : IComparable<ImpactKey>
{
    public int CompareTo(ImpactKey other)
    {
        int cmp = At.CompareTo(other.At);
        if (cmp != 0) return cmp;
        cmp = Target.CompareTo(other.Target);
        if (cmp != 0) return cmp;
        cmp = SkillId.CompareTo(other.SkillId);
        if (cmp != 0) return cmp;
        return Generation.CompareTo(other.Generation);
    }
}

public sealed class ImpactQueue<T>
{
    private readonly List<(ImpactKey Key, T Item)> heap = [];

    public int Count => heap.Count;

    public T this[int index] => heap[index].Item;

    public void Clear() => heap.Clear();

    public void Add(ImpactKey key, T item)
    {
        heap.Add((key, item));
        int i = heap.Count - 1;
        while (i > 0)
        {
            int parent = (i - 1) >> 1;
            if (heap[parent].Key.CompareTo(heap[i].Key) <= 0) break;
            (heap[parent], heap[i]) = (heap[i], heap[parent]);
            i = parent;
        }
    }

    public T PeekFirst()
    {
        if (heap.Count == 0) throw new InvalidOperationException("empty impact queue");
        return heap[0].Item;
    }

    public T PopFirst()
    {
        if (heap.Count == 0) throw new InvalidOperationException("empty impact queue");
        var first = heap[0].Item;
        int last = heap.Count - 1;
        heap[0] = heap[last];
        heap.RemoveAt(last);
        int i = 0;
        while (true)
        {
            int left = (i << 1) + 1;
            if (left >= heap.Count) break;
            int right = left + 1;
            int smallest = (right < heap.Count && heap[right].Key.CompareTo(heap[left].Key) < 0) ? right : left;
            if (heap[i].Key.CompareTo(heap[smallest].Key) <= 0) break;
            (heap[i], heap[smallest]) = (heap[smallest], heap[i]);
            i = smallest;
        }
        return first;
    }
}

public static class CombatRules
{
    public static (int Index, double Due, bool Ready) NextField(
        IReadOnlyList<double> dueTimes,
        double now,
        double? before,
        double epsilon)
    {
        if (dueTimes.Count == 0) throw new ArgumentException("empty field schedule", nameof(dueTimes));
        int bestIdx = 0;
        double bestDue = dueTimes[0];
        for (int i = 1; i < dueTimes.Count; i++)
        {
            if (dueTimes[i] < bestDue)
            {
                bestDue = dueTimes[i];
                bestIdx = i;
            }
        }
        bool waiting = bestDue > now + epsilon || (before.HasValue && bestDue + epsilon >= before.Value);
        return (bestIdx, bestDue, !waiting);
    }

    public static (int NextCursor, int? Chosen) NextSerial(int cursor, IReadOnlySet<int> occupied)
    {
        for (int i = 0; i < 100; i++)
        {
            cursor = cursor % 100 + 1;
            if (!occupied.Contains(cursor))
            {
                return (cursor, cursor);
            }
        }
        return (cursor, null);
    }

    public static long ChangeValue(long current, long delta, bool percentage, bool exists, bool scene, int count)
    {
        if (!exists && (percentage || !scene || count >= 25))
            return 0;

        if (percentage)
        {
            long raw = current * delta;
            long wrapped = unchecked((int)raw);
            delta = (Math.Abs(wrapped) / 100) * (wrapped < 0 ? -1 : 1);
        }

        return Math.Max(1L, current + delta);
    }

    public static long PercentageHate(long current, long percent) =>
        ChangeValue(current, percent, percentage: true, exists: true, scene: false, count: 0);

    public static void ChangeThreat<TKey>(
        IDictionary<TKey, long> targets,
        TKey key,
        long delta,
        bool percentage,
        bool scenePlayers) where TKey : notnull
    {
        bool exists = targets.TryGetValue(key, out long current);
        long updated = ChangeValue(current, delta, percentage, exists, scenePlayers, targets.Count);
        if (updated != 0)
        {
            targets[key] = updated;
        }
    }

    public static (TKey Target, bool Locked) SelectThreat<TKey>(
        IReadOnlyDictionary<TKey, long> targets,
        TKey? taunt,
        double? tauntExpiresAt,
        double now) where TKey : notnull
    {
        if (targets.Count == 0) throw new InvalidOperationException("threat table is empty");
        if (taunt != null && targets.ContainsKey(taunt) && tauntExpiresAt.HasValue && tauntExpiresAt.Value > now)
        {
            return (taunt, true);
        }

        TKey bestKey = default!;
        long bestVal = long.MinValue;
        bool hasAny = false;
        foreach (var kv in targets)
        {
            if (!hasAny || kv.Value > bestVal)
            {
                bestKey = kv.Key;
                bestVal = kv.Value;
                hasAny = true;
            }
        }
        return (bestKey, false);
    }

    public static double? FinishAt(double now, double? contactEnd, double start, double? recovery, double skip, double? impact)
    {
        if (!contactEnd.HasValue && (!recovery.HasValue || recovery.Value == 0) && !impact.HasValue)
            return null;
        if (contactEnd.HasValue)
            return Math.Max(now, contactEnd.Value);
        if (recovery.HasValue && recovery.Value != 0)
            return Math.Max(now, start + recovery.Value - skip);
        return impact;
    }
}
