using System.Buffers.Binary;

namespace XunXian.Gateway.Transport;

public sealed record SafeAck(ushort DecodedNext, ushort ConsumedNext, int[] Runs)
{
    public void Validate()
    {
        if (NativeTransport.SeqDistance(DecodedNext, ConsumedNext) >= 32768)
            throw new WireException("ACK decoded_next/consumed_next reversed or ambiguous");
        if (Runs.Length % 2 != 0 || Runs.Any(n => n is < 1 or > 32767))
            throw new WireException("ACK runs must alternate missing/present and end with present run");
        if (Runs.Sum() >= 32768)
            throw new WireException("ACK run span exceeds half sequence window");
    }
}

public static class NativeTransportChannels
{
    public static byte[] EncodeAck5(int peerSlot, IReadOnlyDictionary<int, SafeAck> channels)
    {
        if (channels.Count == 0 || channels.Keys.Any(ch => ch is not (0 or 1)))
            throw new WireException("ACK5 only supports Safe channels 0/1");

        using var ms = new MemoryStream();
        ms.Write(NativeTransport.PackHeader(NativeTransport.FrameAck5, peerSlot));
        int mask = 0;
        foreach (int ch in channels.Keys) mask |= 1 << ch;
        ms.WriteByte((byte)mask);

        Span<byte> bounds = stackalloc byte[4];
        foreach (int ch in channels.Keys.OrderBy(c => c))
        {
            var ack = channels[ch];
            ack.Validate();
            BinaryPrimitives.WriteUInt16LittleEndian(bounds[..2], ack.DecodedNext);
            BinaryPrimitives.WriteUInt16LittleEndian(bounds[2..], ack.ConsumedNext);
            ms.Write(bounds);
            foreach (int run in ack.Runs)
            {
                ms.Write(NativeTransport.EncodeVn1(run));
            }
            ms.WriteByte(0);
        }
        return NativeTransport.SealFrame(ms.ToArray());
    }

    public static (int PeerSlot, Dictionary<int, SafeAck> Channels) DecodeAck5(ReadOnlySpan<byte> raw)
    {
        var (kind, slot, _) = NativeTransport.OpenFrame(raw);
        if (kind != NativeTransport.FrameAck5 || raw.Length < 5 || raw[4] == 0 || (raw[4] & ~3) != 0)
            throw new WireException("not a supported Safe ACK5 frame");

        int pos = 5;
        var records = new Dictionary<int, SafeAck>();
        for (int ch = 0; ch < 2; ch++)
        {
            if ((raw[4] & (1 << ch)) == 0) continue;
            if (pos + 4 > raw.Length) throw new WireException("truncated ACK5 channel boundaries");
            ushort decoded = BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(pos, 2));
            ushort consumed = BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(pos + 2, 2));
            pos += 4;
            var runs = new List<int>();
            while (true)
            {
                var (val, next) = NativeTransport.DecodeVn1(raw, pos);
                pos = next;
                if (val == 0) break;
                runs.Add(val);
                if (runs.Count > 32766) throw new WireException("too many ACK5 runs");
            }
            var ack = new SafeAck(decoded, consumed, runs.ToArray());
            ack.Validate();
            records[ch] = ack;
        }
        if (pos != raw.Length) throw new WireException("trailing bytes in ACK5 frame");
        return (slot, records);
    }

    public static byte[] EncodeNoop(int peerSlot, ushort counter = 0)
    {
        var body = new byte[5];
        NativeTransport.PackHeader(NativeTransport.FrameNoop, peerSlot, 0).CopyTo(body, 0);
        BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(3, 2), counter);
        return NativeTransport.SealFrame(body);
    }

    public static (int PeerSlot, ushort Counter) DecodeNoop(ReadOnlySpan<byte> raw)
    {
        if (raw.Length != 6) throw new WireException("NOOP must be 6 bytes");
        var (kind, slot, channel) = NativeTransport.OpenFrame(raw);
        if (kind != NativeTransport.FrameNoop || channel != 0)
            throw new WireException("unexpected NOOP header");
        return (slot, BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(4, 2)));
    }
}

public sealed class SafeReceiver
{
    public int Channel { get; }
    public int LocalSlot { get; }
    public int Window { get; }
    public int MaxMessage { get; }
    public ushort NextSequence { get; private set; }
    public ushort ConsumedSequence { get; private set; }
    public bool AckNeeded { get; private set; }

    private readonly Dictionary<ushort, (byte Flags, byte[] Payload)> pending = [];
    private MemoryStream? fragment;
    private bool fragmentPacked;

    public SafeReceiver(int channel, int localSlot = 0, int window = 1024, int maxMessage = NativeTransport.DefaultMaxMessage)
    {
        if (channel is not (0 or 1) || window is < 1 or >= 32768 || maxMessage < 1)
            throw new WireException("invalid SafeReceiver parameters");
        Channel = channel;
        LocalSlot = localSlot;
        Window = window;
        MaxMessage = maxMessage;
    }

    public List<byte[]> Feed(ReadOnlySpan<byte> raw, Func<ReadOnlySpan<byte>, byte[]> decrypt)
    {
        var (kind, slot, channel) = NativeTransport.OpenFrame(raw);
        if (kind != NativeTransport.FrameData || slot != LocalSlot || channel != Channel || raw.Length <= 7)
            throw new WireException("unexpected DATA direction/slot/channel");

        ushort seq = BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(4, 2));
        int delta = NativeTransport.SeqDistance(seq, NextSequence);
        if (delta >= 32768)
        {
            AckNeeded = true;
            return [];
        }
        if (delta >= Window) throw new WireException("DATA beyond receive window");

        byte flags = raw[6];
        byte[] payload = raw[7..].ToArray();
        if (pending.TryGetValue(seq, out var existing))
        {
            if (existing.Flags != flags || !existing.Payload.AsSpan().SequenceEqual(payload))
                throw new WireException("conflicting duplicate DATA for buffered sequence");
            AckNeeded = true;
            return [];
        }

        pending[seq] = (flags, payload);
        AckNeeded = true;
        var messages = new List<byte[]>();

        while (pending.Remove(NextSequence, out var item))
        {
            NextSequence = unchecked((ushort)(NextSequence + 1));
            var plain = decrypt(item.Payload);
            bool isFragment = (item.Flags & 0x01) != 0;
            bool isLast = (item.Flags & 0x02) != 0;
            bool isPacked = (item.Flags & 0x04) != 0;

            if (!isFragment)
            {
                if (fragment != null) throw new WireException("unterminated fragment before standalone message");
                if (isPacked) messages.AddRange(NativeTransport.UnpackMessages(plain));
                else messages.Add(plain);
                ConsumedSequence = NextSequence;
            }
            else
            {
                if (fragment == null)
                {
                    fragment = new MemoryStream();
                    fragmentPacked = isPacked;
                }
                if (fragment.Length + plain.Length > MaxMessage)
                    throw new WireException("reassembled message exceeds MaxMessage");
                fragment.Write(plain);
                if (isLast)
                {
                    var full = fragment.ToArray();
                    bool packed = fragmentPacked;
                    fragment.Dispose();
                    fragment = null;
                    fragmentPacked = false;
                    if (packed) messages.AddRange(NativeTransport.UnpackMessages(full));
                    else messages.Add(full);
                    ConsumedSequence = NextSequence;
                }
            }
        }
        return messages;
    }

    public SafeAck BuildAck()
    {
        AckNeeded = false;
        return new SafeAck(NextSequence, ConsumedSequence, []);
    }
}
