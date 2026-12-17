using System.Buffers.Binary;
using System.Text;
using XunXian.Gateway.Transport;
using XunXian.Runtime.ControlPlane;

namespace XunXian.Gateway.Session;

public static class GatewayLobby
{
    private static readonly Encoding LineNameEncoding = CodePagesEncodingProvider.Instance.GetEncoding(936,
        EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)!;

    public static bool IsValidLineName(string name)
    {
        try { return !name.Contains('\0') && LineNameEncoding.GetByteCount(name) is > 0 and <= byte.MaxValue; }
        catch (EncoderFallbackException) { return false; }
    }

    internal static byte[] EncodeLineList(GmsLineList message)
    {
        using var bytes = new MemoryStream();
        using var writer = new BinaryWriter(bytes);
        writer.Write((byte)0x70);
        writer.Write((byte)0x07);
        foreach (var entry in message.Entries)
        {
            var name = LineNameEncoding.GetBytes(entry.Name ?? $"{entry.Line}线");
            writer.Write(entry.Line);
            writer.Write(checked((byte)name.Length));
            writer.Write(name);
            writer.Write((byte)0xff);
            writer.Write((byte)1);
            writer.Write((ushort)0);
            writer.Write((byte)1);
        }
        writer.Write((byte)0);
        return bytes.ToArray();
    }

    internal static byte[] EncodeCharacterListEntry(GmsCharacterListEntry message)
    {
        var snapshot = message.Snapshot.Data;
        ReadOnlySpan<byte> payload = message.OriginalClient
            ? CharacterDirectory.EncodeLobbyPreview(snapshot)
            : snapshot;
        var frame = new byte[12 + payload.Length];
        frame[0] = 0x70;
        frame[1] = 0x04;
        frame[2] = 0x00;
        frame[3] = 0x00;
        BinaryPrimitives.WriteUInt64LittleEndian(frame.AsSpan(4, 8), message.CharacterId);
        payload.CopyTo(frame.AsSpan(12));
        return frame;
    }
}
