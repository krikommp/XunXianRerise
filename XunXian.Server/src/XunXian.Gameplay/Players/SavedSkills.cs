using System.Buffers.Binary;

namespace Server;

public static class SavedSkills
{
    const int Skills = 75, ShortcutKinds = 22, ShortcutActions = 23, SummonAuto = 86;

    public static Dictionary<int, int> ReadPlayerSkills(byte[] blob)
    {
        var skills = new Dictionary<int, int>();
        foreach (var group in SaveDocument.Parse(blob).Properties(Skills))
        {
            if (group[0] == 2)
            {
                skills.Clear();
                continue;
            }
            // SaveDocument validates list operations and widths. Deletes carry only the key.
            for (int pos = 3; group[pos] != 0x11;)
            {
                if (group[pos++] == 0x14)
                {
                    skills.Remove(BinaryPrimitives.ReadUInt16LittleEndian(group.AsSpan(pos)));
                    pos += 2;
                }
                else
                {
                    int id = BinaryPrimitives.ReadUInt16LittleEndian(group.AsSpan(pos + 2));
                    skills[id] = group[pos + 4];
                    pos += 6;
                }
            }
        }
        return skills;
    }

    public static (byte[] Blob, int[] Added) GrantPlayerSkills(byte[] blob, IEnumerable<int> skillIds,
        IReadOnlyDictionary<int, int>? ranks = null)
    {
        var existing = ReadPlayerSkills(blob);
        var added = skillIds.Where(id => !existing.ContainsKey(id)).Distinct().ToArray();
        if (added.Any(id => id is <= 0 or > ushort.MaxValue)) throw new InvalidDataException("SKILL_ID");
        if (added.Length == 0) return (blob, added);

        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write((byte)0x10);
        writer.Write((ushort)Skills);
        foreach (int id in added)
        {
            int rank = ranks == null ? 1 : ranks[id];
            if (rank is < 1 or > byte.MaxValue) throw new InvalidDataException("SKILL_RANK");
            writer.Write((byte)0x13);
            writer.Write((ushort)1);
            writer.Write((ushort)id);
            writer.Write((byte)rank);
            writer.Write((byte)0);
        }
        writer.Write((byte)0x11);
        return (SaveDelta.Append(blob, stream.ToArray()), added);
    }

    static Dictionary<int, int> Cells(SaveDocument document, int property) =>
        document.Cells(property).ToDictionary(pair => pair.Key, pair => (int)pair.Value);

    public static Dictionary<int, Dictionary<int, int>> ReadPlayerShortcutProperties(byte[] blob)
    {
        var document = SaveDocument.Parse(blob);
        var shortcuts = new Dictionary<int, Dictionary<int, int>>();
        // Even a clear or an empty group means the player already has shortcut data.
        foreach (int property in new[] { ShortcutKinds, ShortcutActions })
            if (document.Properties(property).Any()) shortcuts[property] = Cells(document, property);
        return shortcuts;
    }

    public static (byte[] Blob, bool Seeded) SeedPlayerShortcuts(byte[] blob,
        IReadOnlyList<(int Slot, int Kind, int Action)> entries)
    {
        if (entries.Count == 0 || ReadPlayerShortcutProperties(blob).Count != 0) return (blob, false);
        var kinds = new Dictionary<int, int>();
        var actions = new Dictionary<int, int>();
        foreach (var (slot, kind, action) in entries)
        {
            if (slot is < 0 or > ushort.MaxValue || kind is not (1 or 2) ||
                action is <= 0 or > ushort.MaxValue || !kinds.TryAdd(slot, kind))
                throw new InvalidDataException("INVALID_SHORTCUT");
            actions.Add(slot, action);
        }
        return (SaveDelta.Append(blob, [.. SaveWriter.Array(ShortcutKinds, kinds, 'B'),
            .. SaveWriter.Array(ShortcutActions, actions, 'H')]), true);
    }

    static int SoldierIndex(int kind) => kind is >= 20 and <= 22
        ? (kind - 20) * 2 : throw new InvalidDataException("SUMMON_TYPE");

    static Dictionary<int, int> SummonCells(SaveDocument document)
    {
        var cells = Cells(document, SummonAuto);
        if (cells.Keys.Any(index => index is < 0 or >= 26)) throw new InvalidDataException("SUMMON_AUTO_CAPACITY");
        return cells;
    }

    public static int[] ReadSoldierAuto(byte[] blob, int kind)
    {
        int start = SoldierIndex(kind);
        var cells = SummonCells(SaveDocument.Parse(blob));
        return [cells.GetValueOrDefault(start), cells.GetValueOrDefault(start + 1)];
    }

    public static byte[] UpdateSoldierAuto(byte[] blob, int kind, IReadOnlyList<int> slots)
    {
        int start = SoldierIndex(kind);
        if (slots.Count != 2 || slots.Any(slot => slot is < 0 or > ushort.MaxValue))
            throw new InvalidDataException("SUMMON_SKILL");
        var document = SaveDocument.Parse(blob);
        var cells = SummonCells(document);
        if (cells.GetValueOrDefault(start) == slots[0] && cells.GetValueOrDefault(start + 1) == slots[1])
            return blob;
        cells[start] = slots[0];
        cells[start + 1] = slots[1];
        return document.Replace(SummonAuto, SaveWriter.Array(SummonAuto, cells, 'H'));
    }
}
