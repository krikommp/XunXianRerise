using System.Buffers.Binary;
using System.Net;
using System.Numerics;
using System.Security.Cryptography;
using System.Text;

namespace XunXian.Gateway.Transport;

public readonly record struct LinePeerSlot(int PeerSlot, int Flags);
public sealed record LineHello(byte[] ClientPublic);
public sealed record LineProof(LinePeerSlot Slot, ushort Counter, byte[] Digest);
public sealed record LineProofAck(LinePeerSlot Slot, ushort Counter, byte[] Nonce);
public readonly record struct LineVersionProbe(string Version, string BuildTag);
public sealed record LineTicket(uint ClientId, IPAddress Address, ushort Port, uint RoutePassword = 0);

internal enum LineControl
{
    Rebind,
    Type4Reply
}

internal readonly ref struct LineHeartbeat(byte typeAndFlags, byte slotLow, ReadOnlySpan<byte> tail)
{
    public byte TypeAndFlags { get; } = typeAndFlags;
    public byte SlotLow { get; } = slotLow;
    public ReadOnlySpan<byte> Tail { get; } = tail;
}

/// <summary>
/// Frame codec for the minimal 3100 line server (line_protocol.py).
/// Pure functions only; no sockets and no session state.
/// </summary>
public static class LineProtocol
{
    public const uint ExchangeMaxClients = 0x7FFFFFFF;
    public const uint ExchangeTimerMs = 100000;
    public const uint ExchangeTimerMs2 = 100000;
    public const int PublicBytes = 128;
    public const int Generator = 2;

    public static readonly BigInteger Prime = BigInteger.Parse(
        "0da9a18547ff03b385cc16508c173a7ef4eb61cb40ef8fef3b31f145051676166b" +
        "cdc3fe6b799fc394d08c26385f9413f896e09117e46209d6923602683cea1009" +
        "24a6ee695281775c619daa94ea8cb3691b4275b0183f1d39639ebc92995fe645" +
        "d6c1bc28d409e585549bbd2c5dcdd6c208b04eadd8b7a6d997f72cbad88390f",
        System.Globalization.NumberStyles.AllowHexSpecifier);

    // Version and build tag from the two verified line captures.
    public static LineVersionProbe LocalVersion { get; } = new("3.5.20", "BO2 CAAFS2");

    public static byte[] EncodeVersionProbe(LineVersionProbe message)
    {
        var buf = new byte[72];
        buf[0] = 0x5b;
        buf[1] = checked((byte)Encoding.ASCII.GetByteCount(message.Version));
        Encoding.ASCII.GetBytes(message.Version, buf.AsSpan(2, 32));
        buf[34] = 0x42;
        Encoding.ASCII.GetBytes(message.BuildTag, buf.AsSpan(40));
        return buf;
    }

    public static byte Checksum(ReadOnlySpan<byte> data)
    {
        uint value = 0;
        for (int offset = 0; offset < data.Length; offset += 4)
        {
            uint chunk = 0;
            int rem = Math.Min(4, data.Length - offset);
            for (int j = 0; j < rem; j++)
            {
                chunk |= (uint)data[offset + j] << (j * 8);
            }
            value ^= chunk;
        }

        uint table = value & 255u;
        for (int i = 0; i < 8; i++)
        {
            table = (table & 1u) != 0 ? (table >> 1) ^ 0xEDB88320u : (table >> 1);
        }
        value ^= table;
        return (byte)((value ^ (value >> 8) ^ (value >> 16) ^ (value >> 24)) & 255u);
    }

    public static byte[] Frame(ReadOnlySpan<byte> body)
    {
        var output = new byte[1 + body.Length];
        output[0] = Checksum(body);
        body.CopyTo(output.AsSpan(1));
        return output;
    }

    public static byte[] Pad128(BigInteger value)
    {
        if (value.Sign < 0 || value.GetByteCount(isUnsigned: true) > PublicBytes)
        {
            throw new ArgumentOutOfRangeException(nameof(value), "value does not fit the pinned group width");
        }
        var output = new byte[PublicBytes];
        value.TryWriteBytes(output, out int written, isUnsigned: true, isBigEndian: true);
        if (written < PublicBytes)
        {
            // TryWriteBytes writes minimally from index 0 when big-endian; shift right to pad with leading zeros.
            var tmp = output[..written].ToArray();
            Array.Clear(output);
            Array.Copy(tmp, 0, output, PublicBytes - written, written);
        }
        return output;
    }

    internal static LineHello DecodeHello(NativeFrameHeader header, ReadOnlySpan<byte> raw)
    {
        if (raw.Length < 7 + PublicBytes || header.Kind != NativeTransport.FrameHello ||
            BinaryPrimitives.ReadUInt16LittleEndian(raw[5..]) != PublicBytes)
            throw new WireException("invalid line HELLO");
        return new(raw.Slice(7, PublicBytes).ToArray());
    }

    internal static LineProof DecodeProof(NativeFrameHeader header, ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 23 || header.Kind != NativeTransport.FrameProof || raw[4] != 1)
            throw new WireException("invalid line proof");
        return new(new(header.PeerSlot, header.Channel), BinaryPrimitives.ReadUInt16LittleEndian(raw[5..]), raw[7..].ToArray());
    }

    internal static void VerifyProof(LineProof proof, ReadOnlySpan<byte> key)
    {
        if (!CryptographicOperations.FixedTimeEquals(proof.Digest, ProofDigest(key, proof.Counter)))
            throw new WireException("invalid line proof");
    }

    public static byte[] ExchangeReply(ReadOnlySpan<byte> serverPublic) =>
        NativeTransport.EncodeChallenge(serverPublic, noopIntervalMs: ExchangeMaxClients,
            dropTimeoutMs: ExchangeTimerMs, addressWindowMs: ExchangeTimerMs2);

    public static byte[] ProofDigest(ReadOnlySpan<byte> key, ushort counter)
    {
        if (key.Length != PublicBytes)
        {
            throw new ArgumentException("128-byte key required", nameof(key));
        }
        var keyHash = MD5.HashData(key);
        Span<byte> input = stackalloc byte[4 + 16];
        BinaryPrimitives.WriteUInt32LittleEndian(input[..4], counter);
        keyHash.CopyTo(input[4..]);
        return MD5.HashData(input);
    }

    public static byte[] ProofFrame(ReadOnlySpan<byte> key, ushort counter, ReadOnlySpan<byte> slot = default)
    {
        Span<byte> slotBytes = stackalloc byte[2];
        if (slot.IsEmpty)
        {
            slotBytes.Clear();
        }
        else if (slot.Length == 2)
        {
            slot.CopyTo(slotBytes);
        }
        else
        {
            throw new ArgumentException("slot must be two bytes", nameof(slot));
        }

        var body = new byte[1 + 2 + 1 + 2 + 16];
        body[0] = 0x08;
        slotBytes.CopyTo(body.AsSpan(1, 2));
        body[3] = 0x01;
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(4, 2), counter);
        ProofDigest(key, counter).CopyTo(body.AsSpan(6, 16));
        return Frame(body);
    }

    public static byte[] ProofAck(ReadOnlySpan<byte> slot, ushort counter, ReadOnlySpan<byte> payload) =>
        EncodeProofAck(new(DecodeSlot(slot), counter, payload.ToArray()));

    public static byte[] EncodeProofAck(LineProofAck message)
    {
        if (message.Nonce.Length != 16) throw new ArgumentException("16-byte ACK payload required", nameof(message));
        var body = new byte[22];
        NativeTransport.PackHeader(NativeTransport.FrameProof, message.Slot.PeerSlot, message.Slot.Flags).CopyTo(body, 0);
        body[3] = 0x02;
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(4), message.Counter);
        message.Nonce.CopyTo(body, 6);
        return Frame(body);
    }

    public static byte[] PackedSlot(int slot, int flags = 4)
    {
        if (slot is < 0 or > 8191) throw new ArgumentOutOfRangeException(nameof(slot));
        return [(byte)(((slot & 31) << 3) | flags), (byte)(slot >> 5)];
    }

    public static byte[] EncodeData(LinePeerSlot slot, ushort sequence, ReadOnlySpan<byte> ciphertext)
    {
        if (ciphertext.Length % 8 != 0) throw new ArgumentException("ciphertext must be block aligned", nameof(ciphertext));
        return NativeTransport.EncodeData(new(new(0x86, slot.PeerSlot, slot.Flags), sequence, 0, ciphertext));
    }

    public static byte[] DataFrame(ReadOnlySpan<byte> ciphertext, ReadOnlySpan<byte> slotBytes, ushort sequence) =>
        EncodeData(DecodeSlot(slotBytes), sequence, ciphertext);

    private static LinePeerSlot DecodeSlot(ReadOnlySpan<byte> slotBytes)
    {
        if (slotBytes.Length != 2) throw new ArgumentException("slot must be two bytes", nameof(slotBytes));
        return new((slotBytes[0] >> 3) | (slotBytes[1] << 5), slotBytes[0] & 7);
    }

    public static byte[] TicketPlain(uint clientId, string ipv4, ushort port)
    {
        if (!IPAddress.TryParse(ipv4, out var address)) throw new ArgumentException("dotted quad required", nameof(ipv4));
        return EncodeTicket(new(clientId, address, port));
    }

    public static byte[] EncodeTicket(LineTicket message)
    {
        if (message.ClientId == 0 || message.Port == 0) throw new ArgumentOutOfRangeException(nameof(message));
        if (message.Address.AddressFamily != System.Net.Sockets.AddressFamily.InterNetwork)
            throw new ArgumentException("dotted quad required", nameof(message));

        var output = new byte[16];
        output[0] = 0x5d;
        BinaryPrimitives.WriteUInt16LittleEndian(output.AsSpan(1), message.Port);
        message.Address.TryWriteBytes(output.AsSpan(3, 4), out _);
        BinaryPrimitives.WriteUInt32LittleEndian(output.AsSpan(7), message.RoutePassword);
        BinaryPrimitives.WriteUInt32LittleEndian(output.AsSpan(11), message.ClientId);
        return output;
    }

    internal static LineHeartbeat DecodeHeartbeat(NativeFrameHeader header, ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 13 || header.Kind != NativeTransport.FrameNoop)
            throw new ArgumentException("not a 13-byte heartbeat", nameof(raw));
        return new(raw[1], raw[2], raw[3..]);
    }

    internal static byte[] EncodeHeartbeatEcho(LineHeartbeat message) =>
        Frame([message.TypeAndFlags, message.SlotLow, .. message.Tail]);

    internal static byte[] EncodeHeartbeatProbe(LineHeartbeat message) => Frame([0, 1, .. message.Tail]);

    internal static byte[] EncodeControl(LineControl control) => control switch
    {
        LineControl.Rebind => Frame([8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
        LineControl.Type4Reply => Frame([0x84, 0, 0, 0, 0, 0, 0]),
        _ => throw new ArgumentOutOfRangeException(nameof(control))
    };

    internal static byte[] EncodeDataAck(LinePeerSlot slot)
    {
        var header = NativeTransport.PackHeader(0x85, slot.PeerSlot, slot.Flags);
        return Frame([.. header, 0x01, 0x01, 0x00, 0x01, 0x00, 0x00]);
    }

    public static byte[] DataAck(ReadOnlySpan<byte> raw)
    {
        if (raw.Length < 4 || (raw[1] & 0x0f) != NativeTransport.FrameData)
            throw new ArgumentException("not an uplink data frame", nameof(raw));
        return EncodeDataAck(DecodeSlot(raw[2..4]));
    }
}
