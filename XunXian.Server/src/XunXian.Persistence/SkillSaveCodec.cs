using System.Buffers.Binary;
using System.Security.Cryptography;
using Server;

namespace XunXian.Persistence;

public sealed record SavedSkillRow(ushort SkillId, byte Rank, byte[] Raw);

public sealed record SavedShortcutRow(int Slot, int Kind, int Action);

public sealed record CharacterSkills(
    IReadOnlyDictionary<ushort, SavedSkillRow> Skills,
    IReadOnlyDictionary<int, SavedShortcutRow> Shortcuts,
    IReadOnlyDictionary<int, ushort> SummonAuto)
{
    public static readonly CharacterSkills Empty = new(
        new Dictionary<ushort, SavedSkillRow>(),
        new Dictionary<int, SavedShortcutRow>(),
        new Dictionary<int, ushort>());

    public bool ValueEquals(CharacterSkills? other)
    {
        if (other == null || Skills.Count != other.Skills.Count || Shortcuts.Count != other.Shortcuts.Count ||
            SummonAuto.Count != other.SummonAuto.Count) return false;
        foreach (var (id, row) in Skills)
            if (!other.Skills.TryGetValue(id, out var otherRow) || !SkillSaveCodec.SameSkill(row, otherRow)) return false;
        foreach (var (slot, row) in Shortcuts)
            if (!other.Shortcuts.TryGetValue(slot, out var otherRow) || row != otherRow) return false;
        foreach (var (slot, skillId) in SummonAuto)
            if (!other.SummonAuto.TryGetValue(slot, out ushort otherSkillId) || skillId != otherSkillId) return false;
        return true;
    }
}

public static class SkillSaveCodec
{
    public const int SkillsProperty = 75, ShortcutKindsProperty = 22, ShortcutActionsProperty = 23, SummonAutoProperty = 86;
    public const int SkillSize = 6, SkillIdOffset = 2, SkillRankOffset = 4;

    public static SavedSkillRow FromRaw(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != SkillSize) throw new InvalidDataException("SKILL_UNIT_LENGTH");
        ushort id = BinaryPrimitives.ReadUInt16LittleEndian(raw[SkillIdOffset..]);
        return new(id, raw[SkillRankOffset], raw.ToArray());
    }

    public static byte[] ProjectRaw(SavedSkillRow skill)
    {
        if (skill.Raw is not { Length: SkillSize }) throw new InvalidDataException("SKILL_UNIT_LENGTH");
        var raw = (byte[])skill.Raw.Clone();
        BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(SkillIdOffset), skill.SkillId);
        raw[SkillRankOffset] = skill.Rank;
        return raw;
    }

    public static bool SameSkill(SavedSkillRow a, SavedSkillRow b) =>
        a.SkillId == b.SkillId && a.Rank == b.Rank && a.Raw.AsSpan().SequenceEqual(b.Raw);

    public static CharacterSkills Read(SaveDocument document)
    {
        Dictionary<ushort, SavedSkillRow> skills = [];
        foreach (var group in document.Properties(SkillsProperty))
        {
            if (group[0] == 2)
            {
                skills.Clear();
                continue;
            }

            int pos = 3;
            while (group[pos] != 0x11)
            {
                if (group[pos++] == 0x14)
                {
                    skills.Remove(BinaryPrimitives.ReadUInt16LittleEndian(group.AsSpan(pos)));
                    pos += sizeof(ushort);
                    continue;
                }

                var row = FromRaw(group.AsSpan(pos, SkillSize));
                skills[row.SkillId] = row;
                pos += SkillSize;
            }
        }

        var kinds = document.Cells(ShortcutKindsProperty);
        var actions = document.Cells(ShortcutActionsProperty);
        Dictionary<int, SavedShortcutRow> shortcuts = [];
        foreach (int slot in kinds.Keys.Union(actions.Keys))
            shortcuts.Add(slot, new(slot, kinds.GetValueOrDefault(slot), actions.GetValueOrDefault(slot)));

        Dictionary<int, ushort> summonAuto = [];
        foreach (var (slot, value) in document.Cells(SummonAutoProperty))
        {
            if (value is < 0 or > ushort.MaxValue) throw new InvalidDataException("SUMMON_SKILL");
            summonAuto.Add(slot, (ushort)value);
        }

        return new(skills, shortcuts, summonAuto);
    }

    public static CharacterSkills Read(byte[] blob) => Read(SaveDocument.Parse(blob));

    public static bool HasSkillProperties(SaveDocument document) =>
        document.HasAnyProperty(SkillsProperty, ShortcutKindsProperty, ShortcutActionsProperty, SummonAutoProperty);

    public static byte[] Strip(SaveDocument document) =>
        document.WithoutProperties(SkillsProperty, ShortcutKindsProperty, ShortcutActionsProperty, SummonAutoProperty);

    public static void Validate(CharacterSkills skills)
    {
        foreach (var (id, row) in skills.Skills)
        {
            if (id != row.SkillId) throw new InvalidDataException("SKILL_ID_MISMATCH");
            if (id == 0) throw new InvalidDataException("SKILL_ID");
            if (row.Raw is not { Length: SkillSize }) throw new InvalidDataException("SKILL_UNIT_LENGTH");
        }

        foreach (var (slot, row) in skills.Shortcuts)
            if (slot != row.Slot || slot < 0 || row.Kind is < 0 or > byte.MaxValue || row.Action is < 0 or > ushort.MaxValue)
                throw new InvalidDataException("INVALID_SHORTCUT");

        foreach (int slot in skills.SummonAuto.Keys)
            if (slot < 0) throw new InvalidDataException("SUMMON_AUTO_SLOT");
    }

    public static byte[] AppendTo(byte[] baseBlob, CharacterSkills skills)
    {
        if (skills.Shortcuts.Count > 0)
        {
            var kinds = skills.Shortcuts.ToDictionary(cell => cell.Key, cell => cell.Value.Kind);
            var actions = skills.Shortcuts.ToDictionary(cell => cell.Key, cell => cell.Value.Action);
            baseBlob = SaveDelta.Append(baseBlob, [.. SaveWriter.Array(ShortcutKindsProperty, kinds, 'B'),
                .. SaveWriter.Array(ShortcutActionsProperty, actions, 'H')]);
        }

        if (skills.Skills.Count > 0)
        {
            using var stream = new MemoryStream();
            using var writer = new BinaryWriter(stream);
            writer.Write((byte)0x10);
            writer.Write((ushort)SkillsProperty);
            foreach (var row in skills.Skills.Values.OrderBy(row => row.SkillId))
            {
                writer.Write((byte)0x13);
                writer.Write(ProjectRaw(row));
            }
            writer.Write((byte)0x11);
            baseBlob = SaveDelta.Append(baseBlob, stream.ToArray());
        }

        if (skills.SummonAuto.Count > 0)
        {
            var cells = skills.SummonAuto.ToDictionary(cell => cell.Key, cell => (int)cell.Value);
            baseBlob = SaveDelta.Append(baseBlob, SaveWriter.Array(SummonAutoProperty, cells, 'H'));
        }

        return baseBlob;
    }

    public static void AppendCanonicalDigest(IncrementalHash hash, CharacterSkills skills)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write(skills.Skills.Count);
        foreach (var row in skills.Skills.Values.OrderBy(row => row.SkillId))
            writer.Write(ProjectRaw(row));

        writer.Write(skills.Shortcuts.Count);
        foreach (var row in skills.Shortcuts.Values.OrderBy(row => row.Slot))
        {
            writer.Write(row.Slot);
            writer.Write(row.Kind);
            writer.Write(row.Action);
        }

        writer.Write(skills.SummonAuto.Count);
        foreach (var (slot, skillId) in skills.SummonAuto.OrderBy(cell => cell.Key))
        {
            writer.Write(slot);
            writer.Write(skillId);
        }

        hash.AppendData(stream.GetBuffer().AsSpan(0, checked((int)stream.Length)));
    }
}
