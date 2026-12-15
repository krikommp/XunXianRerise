using System.Text;

namespace Server;

public static class SaveWriter
{
    static readonly Encoding Gbk = CodePagesEncodingProvider.Instance.GetEncoding(936,
        EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)!;

    public static byte[] VarUInt(int value)
    {
        if (value is < 0 or >= 1 << 30) throw new ArgumentOutOfRangeException(nameof(value));
        int width = value switch { < 64 => 1, < 16384 => 2, < 4194304 => 3, _ => 4 };
        uint packed = ((uint)value << 2) | (uint)(width - 1);
        var bytes = new byte[width];
        for (int i = 0; i < width; i++) bytes[i] = (byte)(packed >> (8 * i));
        return bytes;
    }

    static void Scalar(BinaryWriter writer, ushort propertyId, object value)
    {
        writer.Write((byte)1);
        writer.Write(propertyId);
        switch (value)
        {
            case float f when float.IsFinite(f): writer.Write(f); break;
            case ulong q: writer.Write(q); break;
            case uint i: writer.Write(i); break;
            case ushort h: writer.Write(h); break;
            case byte b: writer.Write(b); break;
            default: throw new ArgumentOutOfRangeException(nameof(value));
        }
    }

    public static byte[] Scalars(IReadOnlyDictionary<int, object> scalars)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        foreach (var key in scalars.Keys.Order())
        {
            Scalar(writer, checked((ushort)key), scalars[key]);
        }
        return stream.ToArray();
    }

    public static byte[] Array(int propertyId, IReadOnlyDictionary<int, int> cells, char format = 'i')
    {
        if (format is not ('i' or 'I' or 'H' or 'B')) throw new ArgumentException("Unsupported cell format", nameof(format));
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write((byte)0x20);
        writer.Write(checked((ushort)propertyId));
        var keys = cells.Keys.Order().ToArray();
        // The first delta starts at -1; later deltas start just past the previous run.
        long cursor = -1;
        for (int start = 0; start < keys.Length;)
        {
            int end = start + 1;
            while (end < keys.Length && keys[end] == keys[end - 1] + 1) end++;
            int count = end - start;
            writer.Write((byte)(count == 1 ? 0x22 : 0x23));
            writer.Write(VarUInt(checked((int)(keys[start] - cursor))));
            if (count > 1) writer.Write(VarUInt(count));
            for (int i = start; i < end; i++)
            {
                int value = cells[keys[i]];
                switch (format)
                {
                    case 'B': writer.Write(checked((byte)value)); break;
                    case 'H': writer.Write(checked((ushort)value)); break;
                    case 'I': writer.Write(checked((uint)value)); break;
                    case 'i': writer.Write(value); break;
                }
            }
            cursor = keys[end - 1] + 1L;
            start = end;
        }
        writer.Write((byte)0x21);
        return stream.ToArray();
    }

    public static byte[] EncodePlayerSave(ulong? onlyId = null, ulong? accountId = null, string? characterName = null,
        ushort? sceneId = null, byte? gzsIndex = null, IReadOnlyList<float>? positionXyz = null,
        uint? totalPlayTime = null, uint? lastLeaveTime = null, IReadOnlyDictionary<int, int>? safeAtbs = null)
    {
        using var stream = new MemoryStream();
        using var writer = new BinaryWriter(stream);
        writer.Write(new byte[] { 0, 11, 0, 11, 0 });
        if (positionXyz != null)
        {
            if (positionXyz.Count != 3) throw new ArgumentException("Expected three coordinates", nameof(positionXyz));
            for (ushort axis = 1; axis <= 3; axis++) Scalar(writer, axis, positionXyz[axis - 1]);
        }
        if (onlyId.HasValue) Scalar(writer, 4, onlyId.Value);
        if (accountId.HasValue) Scalar(writer, 5, accountId.Value);
        if (characterName != null)
        {
            if (characterName.Length == 0 || characterName.Contains('\0'))
                throw new ArgumentException("Invalid character name", nameof(characterName));
            var bytes = Gbk.GetBytes(characterName);
            writer.Write((byte)1);
            writer.Write((ushort)7);
            writer.Write(VarUInt(bytes.Length));
            writer.Write(bytes);
        }
        if (totalPlayTime.HasValue) Scalar(writer, 9, totalPlayTime.Value);
        if (safeAtbs is { Count: > 0 })
        {
            if (safeAtbs.Keys.Any(k => k is not (0 or 1 or 42 or 58 or 59)))
                throw new ArgumentException("Unsafe attribute cell", nameof(safeAtbs));
            writer.Write(Array(10, safeAtbs));
        }
        if (lastLeaveTime.HasValue) Scalar(writer, 26, lastLeaveTime.Value);
        if (sceneId.HasValue) Scalar(writer, 28, sceneId.Value);
        if (gzsIndex.HasValue) Scalar(writer, 36, gzsIndex.Value);
        writer.Write((byte)0xff);
        return stream.ToArray();
    }
}
