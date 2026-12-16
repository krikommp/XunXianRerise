using System.Buffers.Binary;
using System.Numerics;
using System.Security.Cryptography;

namespace XunXian.Gateway.Transport;

public class WireException(string message) : InvalidOperationException(message);
internal sealed class SafeSendWindowFullException() : WireException("send window full");

public readonly record struct NativeFrameHeader(byte Kind, int PeerSlot, int Channel);
public readonly record struct ReasonControlFrame(int PeerSlot, uint Reason);

internal readonly ref struct NativeDataFrame(NativeFrameHeader header, ushort sequence, byte flags, ReadOnlySpan<byte> payload)
{
    public NativeFrameHeader Header { get; } = header;
    public ushort Sequence { get; } = sequence;
    public byte Flags { get; } = flags;
    public ReadOnlySpan<byte> Payload { get; } = payload;
}

public sealed record HelloFrame(byte[] ClientPub128, uint ClientId, uint RoutePassword, bool OriginalClient);

public sealed record ChallengeFrame(
    ushort ServerSlot,
    uint NoopIntervalMs,
    uint DropTimeoutMs,
    uint AddressWindowMs,
    byte[] ServerPub128);

public sealed record ProofFrame(int PeerSlot, ushort Counter, byte[] Digest);

public sealed record ProofAckFrame(int PeerSlot, ushort Counter, byte[] Nonce);

public static class NativeTransport
{
    public const int MaxFragmentPayload = 1017;
    public const int DefaultMaxMessage = 1 << 20;

    public const byte FrameHello = 1;
    public const byte FrameChallenge = 2;
    public const byte FrameReject = 3;
    public const byte FrameClose = 4;
    public const byte FrameAck5 = 5;
    public const byte FrameData = 6;
    public const byte FrameNoop = 7;
    public const byte FrameProof = 8;

    public static byte[] PackHeader(byte kind, int peerSlot, int channel = 0)
    {
        if (peerSlot is < 0 or >= 8192 || channel is < 0 or >= 8)
            throw new WireException("header kind/slot/channel out of range");
        return [kind, (byte)(((peerSlot & 31) << 3) | channel), (byte)(peerSlot >> 5)];
    }

    public static byte[] SealFrame(ReadOnlySpan<byte> body)
    {
        if (body.Length < 3) throw new WireException("frame body shorter than native 3-byte header");
        return LineProtocol.Frame(body);
    }

    public static NativeFrameHeader OpenFrame(ReadOnlySpan<byte> raw)
    {
        if (raw.Length < 4 || raw[0] != LineProtocol.Checksum(raw[1..]))
            throw new WireException("bad frame length or checksum");
        return new((byte)(raw[1] & 0x0f), (raw[2] >> 3) | (raw[3] << 5), raw[2] & 0x07);
    }

    public static byte[] EncodeReject(int peerSlot, uint reason) => EncodeReasonControl(FrameReject, peerSlot, reason);
    public static ReasonControlFrame DecodeReject(ReadOnlySpan<byte> raw) => DecodeReasonControl(raw, FrameReject);

    public static byte[] EncodeClose(int peerSlot, uint reason) => EncodeReasonControl(FrameClose, peerSlot, reason);
    public static ReasonControlFrame DecodeClose(ReadOnlySpan<byte> raw) => DecodeReasonControl(raw, FrameClose);

    private static byte[] EncodeReasonControl(byte kind, int peerSlot, uint reason)
    {
        var hdr = PackHeader(kind, peerSlot);
        var body = new byte[7];
        hdr.CopyTo(body, 0);
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(3, 4), reason);
        return SealFrame(body);
    }

    private static ReasonControlFrame DecodeReasonControl(ReadOnlySpan<byte> raw, byte expectedKind)
    {
        if (raw.Length != 8) throw new WireException($"expected 8-byte control frame type {expectedKind}");
        var (kind, slot, channel) = OpenFrame(raw);
        if (kind != expectedKind || channel != 0)
            throw new WireException($"unexpected control frame type {kind}/channel {channel}");
        return new(slot, BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(4, 4)));
    }

    internal static NativeDataFrame DecodeData(NativeFrameHeader header, ReadOnlySpan<byte> raw)
    {
        if (header.Kind != FrameData || raw.Length <= 7)
            throw new WireException("invalid DATA header or payload length");
        return new(header, BinaryPrimitives.ReadUInt16LittleEndian(raw[4..]), raw[6], raw[7..]);
    }

    internal static byte[] EncodeData(NativeDataFrame message)
    {
        var header = message.Header;
        var body = new byte[6 + message.Payload.Length];
        PackHeader(header.Kind, header.PeerSlot, header.Channel).CopyTo(body, 0);
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(3), message.Sequence);
        body[5] = message.Flags;
        message.Payload.CopyTo(body.AsSpan(6));
        return SealFrame(body);
    }

    public static byte[] EncodeVn1(int value)
    {
        if (value is < 0 or > 32767) throw new WireException("VN1 value out of range [0, 32767]");
        int encoded = (value << 1) | (value > 127 ? 1 : 0);
        return value <= 127
            ? [(byte)encoded]
            : [(byte)(encoded & 0xff), (byte)(encoded >> 8)];
    }

    public static (int Value, int NextOffset) DecodeVn1(ReadOnlySpan<byte> raw, int offset = 0)
    {
        if ((uint)offset >= (uint)raw.Length) throw new WireException("truncated VN1");
        int size = 1 + (raw[offset] & 1);
        if (offset + size > raw.Length) throw new WireException("truncated VN1");
        int val = size == 1 ? raw[offset] >> 1 : BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(offset, 2)) >> 1;
        return (val, offset + size);
    }

    public static byte[] EncodeVn2(int value)
    {
        if (value is < 0 or > 0x3fffffff) throw new WireException("VN2 value out of range");
        int size = 1;
        while (size < 4 && value >= (1 << (8 * size - 2))) size++;
        uint encoded = ((uint)value << 2) | (uint)(size - 1);
        var buf = new byte[size];
        for (int i = 0; i < size; i++) buf[i] = (byte)((encoded >> (8 * i)) & 0xff);
        return buf;
    }

    public static (int Value, int NextOffset) DecodeVn2(ReadOnlySpan<byte> raw, int offset = 0)
    {
        if ((uint)offset >= (uint)raw.Length) throw new WireException("truncated VN2");
        int size = (raw[offset] & 3) + 1;
        if (offset + size > raw.Length) throw new WireException("truncated VN2");
        uint rawInt = 0;
        for (int i = 0; i < size; i++) rawInt |= (uint)raw[offset + i] << (8 * i);
        int value = (int)(rawInt >> 2);
        if (!EncodeVn2(value).AsSpan().SequenceEqual(raw.Slice(offset, size)))
            throw new WireException("noncanonical VN2");
        return (value, offset + size);
    }

    public static byte[] PackMessages(IReadOnlyList<byte[]> messages)
    {
        if (messages.Count == 0) throw new WireException("cannot pack empty message list");
        using var ms = new MemoryStream();
        foreach (var msg in messages)
        {
            if (msg.Length == 0) throw new WireException("packed sub-message must be non-empty");
            ms.Write(EncodeVn2(msg.Length));
            ms.Write(msg);
        }
        return ms.ToArray();
    }

    public static List<byte[]> UnpackMessages(ReadOnlySpan<byte> raw)
    {
        var result = new List<byte[]>();
        int pos = 0;
        while (pos < raw.Length)
        {
            var (len, next) = DecodeVn2(raw, pos);
            if (len == 0 || next + len > raw.Length)
                throw new WireException("invalid or truncated packed message boundary");
            result.Add(raw.Slice(next, len).ToArray());
            pos = next + len;
        }
        return result;
    }

    public static (BigInteger PrivateKey, byte[] Public128) GenerateDhKeyPair()
    {
        Span<byte> buf = stackalloc byte[128];
        RandomNumberGenerator.Fill(buf);
        buf[0] &= 0x7f;
        var priv = new BigInteger(buf, isUnsigned: true, isBigEndian: true);
        if (priv < 2) priv = 2;
        var pub = LineProtocol.Pad128(BigInteger.ModPow(LineProtocol.Generator, priv, LineProtocol.Prime));
        return (priv, pub);
    }

    public static byte[] DeriveSharedKey(BigInteger privateKey, ReadOnlySpan<byte> peerPublic128)
    {
        if (peerPublic128.Length != 128) throw new WireException("DH peer public key must be 128 bytes");
        var pubInt = new BigInteger(peerPublic128, isUnsigned: true, isBigEndian: true);
        if (pubInt <= 1 || pubInt >= LineProtocol.Prime - 1)
            throw new WireException("degenerate or out-of-range DH peer public key");
        return LineProtocol.Pad128(BigInteger.ModPow(pubInt, privateKey, LineProtocol.Prime));
    }

    public static byte[] EncodeHello(ReadOnlySpan<byte> clientPub128, uint clientId, uint routePassword)
    {
        if (clientPub128.Length != 128) throw new WireException("HELLO requires 128-byte client DH public key");
        var body = new byte[143];
        new byte[] { 0x01, 0x04, 0x00, 0x00, 0x80, 0x00 }.CopyTo(body, 0);
        clientPub128.CopyTo(body.AsSpan(6, 128));
        body[134] = 0x08;
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(135, 4), clientId);
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(139, 4), routePassword);
        return SealFrame(body);
    }

    public static HelloFrame DecodeHello(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 144) throw new WireException("HELLO must be exactly 144 bytes");
        var (kind, _, _) = OpenFrame(raw);
        if (kind != FrameHello) throw new WireException("not a type-1 HELLO frame");
        if ((raw[1] is not (0x01 or 0x81)) ||
            !raw.Slice(2, 5).SequenceEqual(new byte[] { 0x04, 0x00, 0x00, 0x80, 0x00 }) ||
            raw[135] != 8)
            throw new WireException("HELLO exchange metadata mismatch");
        var pub = raw.Slice(7, 128).ToArray();
        if (new BigInteger(pub, isUnsigned: true, isBigEndian: true) <= 1)
            throw new WireException("degenerate HELLO public key");
        return new HelloFrame(
            pub,
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(136, 4)),
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(140, 4)), raw[1] == 0x81);
    }

    public static byte[] EncodeChallenge(
        ReadOnlySpan<byte> serverPub128,
        ushort serverSlot = 0,
        uint noopIntervalMs = 0x7fffffff,
        uint dropTimeoutMs = 100000,
        uint addressWindowMs = 100000)
    {
        if (serverPub128.Length != 128) throw new WireException("CHALLENGE requires 128-byte server DH public key");
        if (serverSlot >= 8192) throw new WireException("CHALLENGE server slot out of range");
        var body = new byte[148];
        PackHeader(FrameChallenge, 0, 0).CopyTo(body, 0);
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(3, 2), serverSlot);
        body[5] = 2;
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(6, 4), noopIntervalMs);
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(10, 4), dropTimeoutMs);
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(14, 4), addressWindowMs);
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(18, 2), 128);
        serverPub128.CopyTo(body.AsSpan(20, 128));
        return SealFrame(body);
    }

    public static ChallengeFrame DecodeChallenge(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 149) throw new WireException("CHALLENGE must be exactly 149 bytes");
        var (kind, peerSlot, channel) = OpenFrame(raw);
        ushort serverSlot = BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(4, 2));
        if (kind != FrameChallenge || peerSlot != 0 || channel != 0 || raw[6] != 2 || serverSlot >= 8192)
            throw new WireException("CHALLENGE header mismatch");
        uint noopMs = BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(7, 4));
        uint dropMs = BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(11, 4));
        uint addrMs = BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(15, 4));
        ushort pubLen = BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(19, 2));
        if (pubLen != 128) throw new WireException("CHALLENGE key length mismatch");
        var pub = raw.Slice(21, 128).ToArray();
        if (new BigInteger(pub, isUnsigned: true, isBigEndian: true) <= 1)
            throw new WireException("degenerate CHALLENGE public key");
        return new ChallengeFrame(serverSlot, noopMs, dropMs, addrMs, pub);
    }

    public static byte[] EncodeProof(ReadOnlySpan<byte> sharedKey, ushort counter, int peerSlot = 0)
    {
        var digest = LineProtocol.ProofDigest(sharedKey, counter);
        var body = new byte[22];
        PackHeader(FrameProof, peerSlot, 4).CopyTo(body, 0);
        body[3] = 1;
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(4, 2), counter);
        digest.CopyTo(body.AsSpan(6, 16));
        return SealFrame(body);
    }

    public static ProofFrame DecodeProof(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 23) throw new WireException("PROOF must be exactly 23 bytes");
        var (kind, peerSlot, channel) = OpenFrame(raw);
        if (kind != FrameProof || channel != 4 || raw[4] != 1)
            throw new WireException("not a client type-8 PROOF frame");
        return new ProofFrame(peerSlot, BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(5, 2)), raw.Slice(7, 16).ToArray());
    }

    public static ProofFrame VerifyProof(ReadOnlySpan<byte> raw, ReadOnlySpan<byte> sharedKey)
    {
        var info = DecodeProof(raw);
        var expected = LineProtocol.ProofDigest(sharedKey, info.Counter);
        if (!CryptographicOperations.FixedTimeEquals(info.Digest, expected))
            throw new WireException("DH PROOF digest mismatch");
        return info;
    }

    public static byte[] EncodeProofAck(ushort counter, int peerSlot = 0, ReadOnlySpan<byte> nonce = default)
    {
        var payload = nonce.IsEmpty ? RandomNumberGenerator.GetBytes(16) : nonce.ToArray();
        if (payload.Length != 16) throw new WireException("PROOF ACK nonce must be 16 bytes");
        var body = new byte[22];
        PackHeader(FrameProof, peerSlot, 0).CopyTo(body, 0);
        body[3] = 2;
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(4, 2), counter);
        payload.CopyTo(body.AsSpan(6, 16));
        return SealFrame(body);
    }

    public static ProofAckFrame DecodeProofAck(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 23) throw new WireException("PROOF ACK must be exactly 23 bytes");
        var (kind, peerSlot, channel) = OpenFrame(raw);
        if (kind != FrameProof || channel != 0 || raw[4] != 2)
            throw new WireException("not a server type-8 PROOF ACK frame");
        return new ProofAckFrame(
            peerSlot,
            BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(5, 2)),
            raw.Slice(7, 16).ToArray());
    }

    public static int SeqDistance(int value, int baseSeq) => (value - baseSeq) & 0xffff;
}

public sealed class NativeQuickCrypt
{
    private readonly byte[] key;
    private readonly byte[] feedback;
    private int offset;
    private int packets;

    public NativeQuickCrypt(byte[] key, byte[]? feedback = null, int offset = 0, int packets = 0)
    {
        if (key.Length < 8 || key.Length % 8 != 0)
            throw new WireException("QuickCrypt key must be a non-empty multiple of 8 bytes");
        this.key = key.ToArray();
        this.feedback = feedback != null ? feedback.ToArray() : new byte[8];
        if (this.feedback.Length != 8 || offset < 0 || offset >= this.key.Length || offset % 8 != 0 || packets is < 0 or > 0xffff)
            throw new WireException("invalid QuickCrypt state");
        this.offset = offset;
        this.packets = packets;
    }

    public byte[] Transform(ReadOnlySpan<byte> data, bool decrypt = false)
    {
        var output = new byte[data.Length];
        int blocks = data.Length & ~7;

        for (int start = 0; start < blocks; start += 8)
        {
            byte running = 0;
            for (int i = 0; i < 8; i++)
            {
                byte current = data[start + i];
                byte o = (byte)(current ^ feedback[i] ^ key[offset + i] ^ running);
                output[start + i] = o;
                running = decrypt ? current : o;
            }
            if (decrypt) data.Slice(start, 8).CopyTo(feedback);
            else output.AsSpan(start, 8).CopyTo(feedback);
            offset = (offset + 8) % key.Length;
        }

        int tail = data.Length & 7;
        if (tail > 0)
        {
            var tailSource = data.Slice(blocks, tail).ToArray();
            if (decrypt) PermuteTail(tailSource);

            var tailOutput = new byte[tail];
            byte running = 0;
            for (int i = 0; i < tail; i++)
            {
                byte val = tailSource[i];
                byte o = (byte)(val ^ feedback[i] ^ key[i] ^ running);
                tailOutput[i] = o;
                running = decrypt ? val : o;
            }
            if (!decrypt) PermuteTail(tailOutput);

            if (decrypt) data.Slice(blocks, tail).CopyTo(feedback.AsSpan(0, tail));
            else tailOutput.CopyTo(feedback.AsSpan(0, tail));
            tailOutput.CopyTo(output.AsSpan(blocks, tail));
        }

        packets = (packets + 1) & 0xffff;
        byte low = (byte)(packets & 0xff);
        byte high = (byte)(packets >> 8);
        for (int i = 0; i < 8; i++)
        {
            feedback[i] ^= (i & 1) != 0 ? high : low;
        }

        return output;
    }

    private static void PermuteTail(byte[] tail)
    {
        int parity = (tail[0] + tail[^1]) & 1;
        for (int left = 0; left < tail.Length / 2; left++)
        {
            int right = tail.Length - 1 - left;
            if (((tail[left] + tail[right]) & 1) == parity)
            {
                (tail[left], tail[right]) = (tail[right], tail[left]);
            }
        }
    }
}
