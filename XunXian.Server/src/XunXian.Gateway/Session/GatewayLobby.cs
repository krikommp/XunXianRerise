using System.Buffers.Binary;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Session;

public static class GatewayLobby
{
    internal static byte[] EncodeLineList(GmsLineList message)
    {
        int line = message.Line;
        var name = System.Text.CodePagesEncodingProvider.Instance.GetEncoding(936)!.GetBytes($"{line}线");
        using var bytes = new MemoryStream();
        using var writer = new BinaryWriter(bytes);
        writer.Write((byte)0x70);
        writer.Write((byte)0x07);
        writer.Write(line);
        writer.Write(checked((byte)name.Length));
        writer.Write(name);
        writer.Write((byte)0xff);
        writer.Write((byte)1);
        writer.Write((ushort)0);
        writer.Write((byte)1);
        writer.Write((byte)0);
        return bytes.ToArray();
    }

    internal static byte[] EncodeCharacterPreview(GmsCharacterPreview message)
    {
        var snapshot = message.Snapshot.Data;
        ReadOnlySpan<byte> payload = message.OriginalClient
            ? global::Server.CharacterPreview.Encode(snapshot)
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
