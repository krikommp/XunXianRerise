using System.Security.Cryptography;
using System.Text;
using Server;

namespace XunXian.Persistence;

public sealed record CharacterProfile(
    byte[]? NameGbk,
    string? NameUtf8,
    ushort? DeadArea,
    IReadOnlyDictionary<int, int> Attributes,
    IReadOnlySet<int> Flags)
{
    public static readonly CharacterProfile Empty = new(
        null, null, null,
        new Dictionary<int, int>(),
        new HashSet<int>());

    public int? Model => Attributes.TryGetValue(PlayerAttributeIds.Model, out var value) ? value : null;
    public int? Level => Attributes.TryGetValue(PlayerAttributeIds.Level, out var value) ? value : null;
    public int? Career => Attributes.TryGetValue(PlayerAttributeIds.Career, out var value) ? value : null;
    public int? Money => Attributes.TryGetValue(PlayerAttributeIds.Money, out var value) ? value : null;
    public int? Experience => Attributes.TryGetValue(PlayerAttributeIds.Experience, out var value) ? value : null;

    public bool ValueEquals(CharacterProfile? other)
    {
        if (other == null || DeadArea != other.DeadArea || Attributes.Count != other.Attributes.Count) return false;
        if ((NameGbk == null) != (other.NameGbk == null) || !NameGbk.AsSpan().SequenceEqual(other.NameGbk)) return false;
        foreach (var (key, value) in Attributes)
            if (!other.Attributes.TryGetValue(key, out int otherValue) || value != otherValue) return false;
        return Flags.SetEquals(other.Flags);
    }
}

public static class ProfileSaveCodec
{
    public const int NameProperty = 7, AttributesProperty = 10, FlagsProperty = 15, DeadAreaProperty = 30;
    public const int MaxFlagBytes = 128, MaxFlags = MaxFlagBytes * 8;
    private static readonly Encoding Gbk = CodePagesEncodingProvider.Instance.GetEncoding(936,
        EncoderFallback.ReplacementFallback, DecoderFallback.ReplacementFallback)!;

    public static readonly HashSet<int> CoreAttributeIds =
        [PlayerAttributeIds.Model, PlayerAttributeIds.Level, PlayerAttributeIds.Career, PlayerAttributeIds.Money, PlayerAttributeIds.Experience];

    public static bool IsCoreAttribute(int attrId) => attrId is PlayerAttributeIds.Model or PlayerAttributeIds.Level
        or PlayerAttributeIds.Career or PlayerAttributeIds.Money or PlayerAttributeIds.Experience;

    public static string? DecodeNameUtf8(byte[]? gbk) => gbk is { Length: > 0 } ? Gbk.GetString(gbk) : (gbk == null ? null : "");

    public static CharacterProfile Read(SaveDocument document)
    {
        byte[]? nameGbk = document.Scalar(NameProperty) is byte[] nameBytes ? (byte[])nameBytes.Clone() : null;
        string? nameUtf8 = DecodeNameUtf8(nameGbk);
        ushort? deadArea = document.Scalar(DeadAreaProperty) as ushort?;
        var attributes = new Dictionary<int, int>(document.Cells(AttributesProperty));
        HashSet<int> flags = [];
        foreach (var (cell, value) in document.Cells(FlagsProperty))
        {
            if ((uint)cell >= MaxFlagBytes) throw new InvalidDataException("BIT_FLAG_CAPACITY");
            for (int bit = 0; bit < 8; bit++)
                if ((value & (1 << bit)) != 0) flags.Add(cell * 8 + bit);
        }
        return new(nameGbk, nameUtf8, deadArea, attributes, flags);
    }

    public static CharacterProfile Read(byte[] blob) => Read(SaveDocument.Parse(blob));

    public static bool HasProfileProperties(SaveDocument document) =>
        document.HasAnyProperty(NameProperty, AttributesProperty, FlagsProperty, DeadAreaProperty);

    public static byte[] Strip(SaveDocument document) =>
        document.WithoutProperties(NameProperty, AttributesProperty, FlagsProperty, DeadAreaProperty);

    public static void Validate(CharacterProfile profile)
    {
        foreach (int key in profile.Attributes.Keys)
            if (key < 0) throw new InvalidDataException("ATB_INDEX");
        foreach (int flag in profile.Flags)
            if ((uint)flag >= MaxFlags) throw new InvalidDataException("BIT_FLAG_INDEX");
    }

    public static byte[] AppendTo(byte[] baseBlob, CharacterProfile profile)
    {
        if (profile.NameGbk is byte[] nameGbk)
            baseBlob = SaveDelta.Append(baseBlob, [0x01, NameProperty, 0, ..SaveWriter.VarUInt(nameGbk.Length), ..nameGbk]);
        if (profile.Attributes.Count > 0)
            baseBlob = SaveDelta.Append(baseBlob, SaveWriter.Array(AttributesProperty, profile.Attributes, 'i'));
        if (profile.Flags.Count > 0)
        {
            Dictionary<int, int> packed = [];
            foreach (int flag in profile.Flags)
            {
                int cell = flag / 8;
                packed[cell] = packed.GetValueOrDefault(cell) | (1 << (flag % 8));
            }
            baseBlob = SaveDelta.Append(baseBlob, SaveWriter.Array(FlagsProperty, packed, 'B'));
        }
        if (profile.DeadArea is ushort deadArea)
            baseBlob = SaveDelta.Append(baseBlob, SaveWriter.Scalars(new Dictionary<int, object> { [DeadAreaProperty] = deadArea }));
        return baseBlob;
    }

    public static void AppendCanonicalDigest(IncrementalHash hash, CharacterProfile profile)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write(profile.NameGbk != null);
        if (profile.NameGbk is byte[] nameGbk)
        {
            writer.Write(nameGbk.Length);
            writer.Write(nameGbk);
        }
        writer.Write(profile.DeadArea.HasValue);
        if (profile.DeadArea is ushort deadArea) writer.Write(deadArea);
        writer.Write(profile.Attributes.Count);
        foreach (var (key, value) in profile.Attributes.OrderBy(cell => cell.Key))
        {
            writer.Write(key);
            writer.Write(value);
        }
        writer.Write(profile.Flags.Count);
        foreach (int flag in profile.Flags.Order()) writer.Write(flag);
        hash.AppendData(stream.GetBuffer().AsSpan(0, checked((int)stream.Length)));
    }
}
