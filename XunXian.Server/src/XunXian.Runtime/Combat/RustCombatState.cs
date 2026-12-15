using Server;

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
    private readonly List<Impact> heap = [];
    private readonly Dictionary<ulong, T> items = [];
    private ulong nextToken;

    public int Count => heap.Count;

    public T this[int index] => items[heap[index].Token];

    public void Clear()
    {
        heap.Clear();
        items.Clear();
        nextToken = 0;
    }

    public void Add(ImpactKey key, T item)
    {
        ulong token = nextToken++;
        items[token] = item;
        heap.Add(new Impact(key.At, key.Target, key.SkillId, key.Generation, token));
        CombatState.Heap(System.Runtime.InteropServices.CollectionsMarshal.AsSpan(heap), remove: false);
    }

    public T PeekFirst()
    {
        if (heap.Count == 0) throw new InvalidOperationException("empty impact queue");
        return items[heap[0].Token];
    }

    public T PopFirst()
    {
        if (heap.Count == 0) throw new InvalidOperationException("empty impact queue");
        ulong token = heap[0].Token;
        CombatState.Heap(System.Runtime.InteropServices.CollectionsMarshal.AsSpan(heap), remove: true);
        heap.RemoveAt(heap.Count - 1);
        var item = items[token];
        items.Remove(token);
        return item;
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
        var arr = dueTimes as double[] ?? dueTimes.ToArray();
        int raw = CombatState.Field(arr, now, before ?? double.NaN, epsilon);
        int index = raw >= 0 ? raw : ~raw;
        return (index, arr[index], raw >= 0);
    }

    public static (int NextCursor, int? Chosen) NextSerial(int cursor, IReadOnlySet<int> occupied)
    {
        ulong low = 0, high = 0;
        foreach (int slot in occupied)
        {
            if (slot is >= 1 and <= 64) low |= 1UL << (slot - 1);
            else if (slot is >= 65 and <= 100) high |= 1UL << (slot - 65);
        }
        byte chosen = CombatState.Serial((byte)(cursor % 100), low, high);
        if (chosen == 0)
            return ((cursor - 1 + 100) % 100 + 1, null);
        return (chosen, chosen);
    }

    public static long ChangeValue(long current, long delta, bool percentage, bool exists, bool scene, int count) =>
        CombatState.Change(current, delta, percentage, exists, scene, count);

    public static long PercentageHate(long current, long percent) =>
        CombatState.Change(current, percent, percentage: true, exists: true, scene: false, count: 0);

    public static void ChangeThreat<TKey>(
        IDictionary<TKey, long> targets,
        TKey key,
        long delta,
        bool percentage,
        bool scenePlayers) where TKey : notnull
    {
        bool exists = targets.TryGetValue(key, out long current);
        long updated = CombatState.Change(current, delta, percentage, exists, scenePlayers, targets.Count);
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
        var keys = new TKey[targets.Count];
        var scores = new long[targets.Count];
        int tauntIdx = -1;
        int i = 0;
        foreach (var kv in targets)
        {
            keys[i] = kv.Key;
            scores[i] = kv.Value;
            if (taunt != null && EqualityComparer<TKey>.Default.Equals(kv.Key, taunt))
                tauntIdx = i;
            i++;
        }
        var (index, locked) = CombatState.Select(scores, tauntIdx, tauntExpiresAt ?? 0, now);
        return (keys[index], locked);
    }

    public static double? FinishAt(double now, double? contactEnd, double start, double? recovery, double skip, double? impact)
    {
        if (!contactEnd.HasValue && (!recovery.HasValue || recovery.Value == 0) && !impact.HasValue)
            return null;
        return CombatState.Finish(
            now,
            contactEnd.HasValue,
            contactEnd ?? 0,
            start,
            recovery ?? 0,
            skip,
            impact ?? 0);
    }
}
