using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

public sealed record SavedQuestUnit(byte Flags, byte Timeout, ushort QuestId, ulong OnlyId, ushort[] Progress);

public static class SavedQuests
{
    const int FlagProperty = 11, FlagBytes = 3200, ListProperty = 77;

    static (int Index, int Shift, int Value) FlagCell(byte[] blob, int questId)
    {
        if (questId is < 0 or >= FlagBytes * 4) throw new InvalidDataException("QUEST_FLAG_INDEX");
        var flags = SaveDocument.Parse(blob).Cells(FlagProperty);
        if (flags.Keys.Any(index => index >= FlagBytes)) throw new InvalidDataException("QUEST_FLAG_CAPACITY");
        return (questId / 4, questId % 4 * 2, flags.GetValueOrDefault(questId / 4));
    }

    public static int ReadStatus(byte[] blob, int questId)
    {
        var (_, shift, value) = FlagCell(blob, questId);
        return (value >> shift) & 3;
    }

    public static byte[] UpdateStatus(byte[] blob, int questId, int status)
    {
        if (status is < 0 or > 3) throw new InvalidDataException("QUEST_FLAG_STATUS");
        var (index, shift, value) = FlagCell(blob, questId);
        int updated = (value & ~(3 << shift)) | (status << shift);
        if (updated == value) return blob;
        return SaveDelta.Append(blob, SaveWriter.Array(FlagProperty, new Dictionary<int, int> { [index] = updated }, 'B'));
    }

    public static IReadOnlyDictionary<int, SavedQuestUnit> ReadUnits(byte[] blob)
    {
        var units = new Dictionary<int, SavedQuestUnit>();
        foreach (var group in SaveDocument.Parse(blob).Properties(ListProperty))
        {
            if (group[0] == 2)
            {
                units.Clear();
                continue;
            }
            // SaveDocument validated operation widths. Deletes carry just the key.
            using var reader = new BinaryReader(new MemoryStream(group, 3, group.Length - 3));
            byte operation;
            while ((operation = reader.ReadByte()) != 0x11)
            {
                if (operation == 0x14)
                {
                    units.Remove(reader.ReadUInt16());
                    continue;
                }
                var unit = new SavedQuestUnit(reader.ReadByte(), reader.ReadByte(), reader.ReadUInt16(),
                    reader.ReadUInt64(), [reader.ReadUInt16(), reader.ReadUInt16(), reader.ReadUInt16(), reader.ReadUInt16()]);
                units[unit.QuestId] = unit;
            }
        }
        return units;
    }

    static byte[] WriteUnit(byte[] blob, byte operation, SavedQuestUnit unit)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write((byte)0x10);
        writer.Write((ushort)ListProperty);
        writer.Write(operation);
        writer.Write(unit.Flags);
        writer.Write(unit.Timeout);
        writer.Write(unit.QuestId);
        writer.Write(unit.OnlyId);
        foreach (ushort value in unit.Progress) writer.Write(value);
        writer.Write((byte)0x11);
        return SaveDelta.Append(blob, stream.ToArray());
    }

    public static byte[] AppendUnit(byte[] blob, int questId, ulong onlyId, int timeout)
    {
        if (questId is <= 0 or >= FlagBytes * 4) throw new InvalidDataException("QUEST_FLAG_INDEX");
        if (onlyId == 0) throw new InvalidDataException("INVALID_UINT64");
        if (timeout is < 0 or > 255) throw new InvalidDataException("INVALID_UINT8");
        var units = ReadUnits(blob);
        if (units.ContainsKey(questId)) throw new InvalidDataException("QUEST_ALREADY_ACTIVE");
        if (units.Values.Any(unit => unit.OnlyId == onlyId)) throw new InvalidDataException("QUEST_DUPLICATE_ONLY_ID");
        return WriteUnit(blob, 0x13, new(0, (byte)timeout, (ushort)questId, onlyId, new ushort[4]));
    }

    public static byte[] UpdateProgress(byte[] blob, int questId, int slot, int value)
    {
        if (slot is < 0 or >= 4 || value is < 0 or > ushort.MaxValue) throw new InvalidDataException("QUEST_PROGRESS");
        var unit = ReadUnits(blob)[questId];
        unit.Progress[slot] = (ushort)value;
        return WriteUnit(blob, 0x12, unit);
    }

    public static byte[] RemoveUnit(byte[] blob, int questId)
    {
        if (!ReadUnits(blob).ContainsKey(questId)) throw new InvalidDataException("QUEST_NOT_ACTIVE");
        byte[] group = [0x10, ListProperty, 0, 0x14, 0, 0, 0x11];
        WriteUInt16LittleEndian(group.AsSpan(4), (ushort)questId);
        return SaveDelta.Append(blob, group);
    }
}
