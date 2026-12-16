namespace Server;

public static class SavedPlayerState
{
    public static HashSet<int> UnlockedFlags(SaveDocument save)
    {
        HashSet<int> result = [];
        foreach (var (cell, value) in save.Cells(15))
        {
            if ((uint)cell >= 128) throw new InvalidDataException("BIT_FLAG_CAPACITY");
            for (int bit = 0; bit < 8; bit++)
                if ((value & (1 << bit)) != 0) result.Add(cell * 8 + bit);
        }
        return result;
    }

    public static byte[] UpdateBitFlags(byte[] blob, IReadOnlyDictionary<int,bool> updates)
    {
        var current = SaveDocument.Parse(blob).Cells(15);
        Dictionary<int,int> delta = [];
        foreach (var (index, enabled) in updates)
        {
            if ((uint)index >= 1024) throw new InvalidDataException("BIT_FLAG_INDEX");
            int cell = index / 8, mask = 1 << (index % 8);
            int original = current.GetValueOrDefault(cell);
            int before = delta.GetValueOrDefault(cell, original);
            int after = enabled ? before | mask : before & ~mask;
            if (after != original) delta[cell] = after;
        }
        return delta.Count == 0 ? blob : SaveDelta.Append(blob, SaveWriter.Array(15, delta, 'B'));
    }

    public static byte[] SetDeathArea(byte[] blob, ushort area) =>
        SaveDelta.Append(blob, SaveWriter.Scalars(new Dictionary<int, object> { [30] = area }));

    public static byte[] UpdateAttributes(byte[] blob, IReadOnlyDictionary<int,int> updates) =>
        UpdateWords(blob, 10, updates, 96, "ATB_CAPACITY");

    public static byte[] UpdateDwordFlags(byte[] blob, IReadOnlyDictionary<int,uint> updates) =>
        UpdateWords(blob, 19, updates.ToDictionary(k => k.Key, v => unchecked((int)v.Value)), 256, "DWORD_FLAG_INDEX");

    private static byte[] UpdateWords(byte[] blob, int property, IReadOnlyDictionary<int,int> updates,
        int capacity, string error)
    {
        var current = SaveDocument.Parse(blob).Cells(property);
        Dictionary<int,int> delta = [];
        foreach (var (index, value) in updates)
        {
            if ((uint)index >= capacity) throw new InvalidDataException(error);
            if (current.GetValueOrDefault(index) != value) delta[index] = value;
        }
        // Signed and unsigned cells have the same four-byte little-endian representation.
        return delta.Count == 0 ? blob : SaveDelta.Append(blob, SaveWriter.Array(property, delta));
    }
}
