using System.Security.Cryptography;
using Server;

namespace XunXian.Persistence;

public sealed record SavedQuestUnit(byte Flags, byte Timeout, ushort QuestId, ulong OnlyId, ushort[] Progress);

public sealed record CharacterQuests(
    IReadOnlyDictionary<ushort, byte> Flags,
    IReadOnlyDictionary<ushort, SavedQuestUnit> Active)
{
    public static readonly CharacterQuests Empty = new(
        System.Collections.Immutable.ImmutableDictionary<ushort, byte>.Empty,
        System.Collections.Immutable.ImmutableDictionary<ushort, SavedQuestUnit>.Empty);

    public byte StatusOf(ushort questId) => Flags.GetValueOrDefault(questId);

    public bool ValueEquals(CharacterQuests? other)
    {
        if (other == null || Active.Count != other.Active.Count ||
            Flags.Count(flag => flag.Value != 0) != other.Flags.Count(flag => flag.Value != 0)) return false;
        foreach (var (questId, status) in Flags)
            if (status != 0 && other.StatusOf(questId) != status) return false;
        foreach (var (questId, unit) in Active)
            if (!other.Active.TryGetValue(questId, out var otherUnit) || !QuestSaveCodec.SameUnit(unit, otherUnit)) return false;
        return true;
    }
}

public static class QuestSaveCodec
{
    public const int FlagProperty = 11, FlagBytes = 3200, MaxQuestCount = FlagBytes * 4, ListProperty = 77;

    public static CharacterQuests Read(SaveDocument document)
    {
        Dictionary<ushort, byte> flags = [];
        foreach (var (cellIndex, value) in document.Cells(FlagProperty))
        {
            if (cellIndex is < 0 or >= FlagBytes) throw new InvalidDataException("QUEST_FLAG_CAPACITY");
            for (int slot = 0; slot < 4; slot++)
            {
                byte status = (byte)((value >> (slot * 2)) & 3);
                if (status != 0) flags.Add((ushort)(cellIndex * 4 + slot), status);
            }
        }

        Dictionary<ushort, SavedQuestUnit> active = [];
        foreach (var group in document.Properties(ListProperty))
        {
            if (group[0] == 2)
            {
                active.Clear();
                continue;
            }

            using var reader = new BinaryReader(new MemoryStream(group, 3, group.Length - 3));
            byte operation;
            while ((operation = reader.ReadByte()) != 0x11)
            {
                if (operation == 0x14)
                {
                    active.Remove(reader.ReadUInt16());
                    continue;
                }
                if (operation is not (0x12 or 0x13)) throw new InvalidDataException("QUEST_LIST_OPERATION");
                var unit = new SavedQuestUnit(reader.ReadByte(), reader.ReadByte(), reader.ReadUInt16(),
                    reader.ReadUInt64(), [reader.ReadUInt16(), reader.ReadUInt16(), reader.ReadUInt16(), reader.ReadUInt16()]);
                active[unit.QuestId] = unit;
            }
        }
        return new(flags, active);
    }

    public static CharacterQuests Read(byte[] blob) => Read(SaveDocument.Parse(blob));
    public static byte[] Strip(SaveDocument document) => document.WithoutProperties(FlagProperty, ListProperty);
    public static byte[] Strip(byte[] blob) => Strip(SaveDocument.Parse(blob));
    public static bool HasQuestProperties(SaveDocument document) => document.HasAnyProperty(FlagProperty, ListProperty);

    public static byte[] StripOrKeep(byte[] blob, out CharacterQuests? extracted)
    {
        var document = SaveDocument.Parse(blob);
        if (HasQuestProperties(document))
        {
            extracted = Read(document);
            return Strip(document);
        }
        extracted = null;
        return blob;
    }

    public static byte[] AppendTo(byte[] baseBlob, CharacterQuests quests)
    {
        Dictionary<int, int> packed = [];
        foreach (var (questId, status) in quests.Flags)
        {
            if (status == 0) continue;
            int index = questId / 4;
            packed[index] = packed.GetValueOrDefault(index) | (status << (questId % 4 * 2));
        }
        if (packed.Count > 0) baseBlob = SaveDelta.Append(baseBlob, SaveWriter.Array(FlagProperty, packed, 'B'));
        if (quests.Active.Count == 0) return baseBlob;

        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write((byte)0x10);
        writer.Write((ushort)ListProperty);
        foreach (var unit in quests.Active.Values.OrderBy(unit => unit.QuestId))
        {
            writer.Write((byte)0x13);
            WriteUnit(writer, unit);
        }
        writer.Write((byte)0x11);
        return SaveDelta.Append(baseBlob, stream.ToArray());
    }

    public static void AppendCanonicalDigest(IncrementalHash hash, CharacterQuests quests)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write(quests.Flags.Count(flag => flag.Value != 0));
        foreach (var (questId, status) in quests.Flags.OrderBy(flag => flag.Key))
        {
            if (status == 0) continue;
            writer.Write(questId);
            writer.Write(status);
        }
        writer.Write(quests.Active.Count);
        foreach (var unit in quests.Active.Values.OrderBy(unit => unit.QuestId)) WriteUnit(writer, unit);
        hash.AppendData(stream.GetBuffer().AsSpan(0, checked((int)stream.Length)));
    }

    private static void WriteUnit(BinaryWriter writer, SavedQuestUnit unit)
    {
        writer.Write(unit.Flags);
        writer.Write(unit.Timeout);
        writer.Write(unit.QuestId);
        writer.Write(unit.OnlyId);
        for (int slot = 0; slot < 4; slot++) writer.Write(unit.Progress[slot]);
    }

    public static SavedQuestUnit CloneUnit(SavedQuestUnit unit) => unit with { Progress = (ushort[])unit.Progress.Clone() };

    public static bool SameUnit(SavedQuestUnit a, SavedQuestUnit b) =>
        a.Flags == b.Flags && a.Timeout == b.Timeout && a.QuestId == b.QuestId && a.OnlyId == b.OnlyId &&
        a.Progress.SequenceEqual(b.Progress);

    public static void Validate(CharacterQuests quests)
    {
        foreach (var (questId, status) in quests.Flags)
        {
            if (questId >= MaxQuestCount) throw new InvalidDataException("QUEST_FLAG_INDEX");
            if (status is < 1 or > 3) throw new InvalidDataException("QUEST_FLAG_STATUS");
        }

        HashSet<ulong> onlyIds = [];
        foreach (var (questId, unit) in quests.Active)
        {
            if (questId != unit.QuestId || questId is 0 or >= MaxQuestCount) throw new InvalidDataException("QUEST_FLAG_INDEX");
            if (unit.OnlyId == 0) throw new InvalidDataException("INVALID_UINT64");
            if (unit.Progress is not { Length: 4 }) throw new InvalidDataException("QUEST_PROGRESS");
            if (!onlyIds.Add(unit.OnlyId)) throw new InvalidDataException("QUEST_DUPLICATE_ONLY_ID");
        }
    }
}
