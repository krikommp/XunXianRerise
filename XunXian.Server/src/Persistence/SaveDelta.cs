namespace Server;

internal static class SaveDelta
{
    internal const int Limit = 16 * 1024 * 1024;

    internal static string Encode(byte[] original,byte[] changed)
    {
        int start=original.Length-1;
        if (changed.Length<=start || !original.AsSpan(0,start).SequenceEqual(changed.AsSpan(0,start)) || changed[^1]!=0xff)
            throw new InvalidDataException("invalid appended save delta");
        return Convert.ToBase64String(changed,start,changed.Length-original.Length);
    }

    internal static byte[] Decode(string text) => Convert.FromBase64String(text);

    // Caller has already parsed the original stream; keep unrelated records byte-for-byte.
    public static byte[] Append(byte[] blob, byte[] group)
    {
        if (blob.Length == 0 || blob[^1] != 0xff || group.Length > Limit - blob.Length)
            throw new InvalidDataException("PLAYER_STREAM_LENGTH");
        if (group.Length == 0) return blob;
        byte[] result = new byte[blob.Length + group.Length];
        blob.AsSpan(0, blob.Length - 1).CopyTo(result);
        group.CopyTo(result, blob.Length - 1);
        result[^1] = 0xff;
        return result;
    }
}
