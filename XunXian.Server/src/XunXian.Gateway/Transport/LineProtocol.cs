using System.Buffers.Binary;
using System.Net;
using System.Numerics;
using System.Security.Cryptography;
using System.Text;

namespace XunXian.Gateway.Transport;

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

    public static readonly byte[] V30Probe = BuildV30Probe();

    private static byte[] BuildV30Probe()
    {
        var buf = new byte[72];
        buf[0] = 0x5b;
        buf[1] = 0x06;
        "3.5.20"u8.CopyTo(buf.AsSpan(2));
        buf[34] = 0x42;
        "BO2 CAAFS2"u8.CopyTo(buf.AsSpan(40));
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

    public static byte[] ReadLineHello(ReadOnlySpan<byte> raw)
    {
        if (raw.Length < 7 + PublicBytes || NativeTransport.OpenFrame(raw).Kind != NativeTransport.FrameHello ||
            BinaryPrimitives.ReadUInt16LittleEndian(raw[5..]) != PublicBytes)
            throw new WireException("invalid line HELLO");
        return raw.Slice(7,PublicBytes).ToArray();
    }

    public static byte[] ConfirmLineProof(ReadOnlySpan<byte> raw, byte[] key)
    {
        if (raw.Length != 23 || NativeTransport.OpenFrame(raw).Kind != NativeTransport.FrameProof || raw[4]!=1 ||
            !CryptographicOperations.FixedTimeEquals(raw[7..],ProofDigest(key,BinaryPrimitives.ReadUInt16LittleEndian(raw[5..]))))
            throw new WireException("invalid line proof");
        return ProofAck(raw[2..4],unchecked((ushort)DateTimeOffset.UtcNow.ToUnixTimeMilliseconds()),RandomNumberGenerator.GetBytes(16));
    }

    public static byte[] ExchangeReply(ReadOnlySpan<byte> serverPublic)
    {
        if (serverPublic.Length != PublicBytes)
        {
            throw new ArgumentException("128-byte server public required", nameof(serverPublic));
        }
        var body = new byte[1 + 4 + 1 + 14 + PublicBytes];
        body[0] = 0x02;
        body[5] = 0x02;
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(6, 4), ExchangeMaxClients);
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(10, 4), ExchangeTimerMs);
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(14, 4), ExchangeTimerMs2);
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(18, 2), PublicBytes);
        serverPublic.CopyTo(body.AsSpan(20));
        return Frame(body);
    }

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

    public static byte[] ProofAck(ReadOnlySpan<byte> slot, ushort counter, ReadOnlySpan<byte> payload)
    {
        if (slot.Length != 2) throw new ArgumentException("slot must be two bytes", nameof(slot));
        if (payload.Length != 16) throw new ArgumentException("16-byte ACK payload required", nameof(payload));
        var body = new byte[1 + 2 + 1 + 2 + 16];
        body[0] = 0x08;
        slot.CopyTo(body.AsSpan(1, 2));
        body[3] = 0x02;
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(4, 2), counter);
        payload.CopyTo(body.AsSpan(6, 16));
        return Frame(body);
    }

    public static byte[] PackedSlot(int slot, int flags = 4)
    {
        if (slot is < 0 or > 8191) throw new ArgumentOutOfRangeException(nameof(slot));
        return [(byte)(((slot & 31) << 3) | flags), (byte)(slot >> 5)];
    }

    public static byte[] DataFrame(ReadOnlySpan<byte> ciphertext, ReadOnlySpan<byte> slotBytes, ushort sequence)
    {
        if (slotBytes.Length != 2) throw new ArgumentException("slot must be two bytes", nameof(slotBytes));
        if (ciphertext.Length % 8 != 0) throw new ArgumentException("ciphertext must be block aligned", nameof(ciphertext));

        var body = new byte[1 + 2 + 2 + 1 + ciphertext.Length];
        body[0] = 0x86;
        slotBytes.CopyTo(body.AsSpan(1, 2));
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(3, 2), sequence);
        body[5] = 0x00;
        ciphertext.CopyTo(body.AsSpan(6));
        return Frame(body);
    }

    public static byte[] TicketPlain(uint clientId, string ipv4, ushort port)
    {
        if (clientId == 0 || port == 0) throw new ArgumentOutOfRangeException(nameof(clientId));
        if (!IPAddress.TryParse(ipv4, out var ip) || ip.AddressFamily != System.Net.Sockets.AddressFamily.InterNetwork)
        {
            throw new ArgumentException("dotted quad required", nameof(ipv4));
        }

        var output = new byte[16];
        output[0] = 0x5d;
        BinaryPrimitives.WriteUInt16LittleEndian(output.AsSpan(1, 2), port);
        ip.GetAddressBytes().CopyTo(output.AsSpan(3, 4));
        BinaryPrimitives.WriteUInt32LittleEndian(output.AsSpan(7, 4), 0);
        BinaryPrimitives.WriteUInt32LittleEndian(output.AsSpan(11, 4), clientId);
        output[15] = 0x00;
        return output;
    }

    public static byte[] HeartbeatEcho(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 13 || (raw[1] & 0x0f) != 7)
        {
            throw new ArgumentException("not a 13-byte heartbeat", nameof(raw));
        }
        return raw.ToArray();
    }

    public static byte[] HeartbeatProbe(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 13)
        {
            throw new ArgumentException("not a 13-byte heartbeat", nameof(raw));
        }
        var body = raw[1..].ToArray();
        body[0] = 0x00;
        body[1] = 0x01;
        return Frame(body);
    }

    public static byte[] RebindFrame() => Frame(new byte[12].Select((_, i) => i == 0 ? (byte)0x08 : (byte)0).ToArray());

    public static byte[] DataAck(ReadOnlySpan<byte> raw)
    {
        if (raw.Length < 4 || (raw[1] & 0x0f) != 6)
        {
            throw new ArgumentException("not an uplink data frame", nameof(raw));
        }
        Span<byte> body = [0x85, raw[2], raw[3], 0x01, 0x01, 0x00, 0x01, 0x00, 0x00];
        return Frame(body);
    }

    public static byte[] Type4Reply() => Frame([0x84, 0, 0, 0, 0, 0, 0]);
}
