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

public sealed record NoopFrame(int Slot, uint SentAt, uint EchoedAt, byte Stage);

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

    public static byte[] EncodeNoop(int peerSlot, uint sentAt, uint echoedAt, byte stage)
    {
        var body = new byte[12];
        NativeTransport.PackHeader(NativeTransport.FrameNoop, peerSlot, 0).CopyTo(body, 0);
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(3, 4), sentAt);
        BinaryPrimitives.WriteUInt32LittleEndian(body.AsSpan(7, 4), echoedAt);
        body[11] = stage;
        return NativeTransport.SealFrame(body);
    }

    public static NoopFrame DecodeNoop(ReadOnlySpan<byte> raw, int? localSlot = null)
    {
        if (raw.Length != 13) throw new WireException("NOOP must be exactly 13 bytes");
        var (kind, slot, channel) = NativeTransport.OpenFrame(raw);
        if (kind != NativeTransport.FrameNoop || channel != 0)
            throw new WireException("not a canonical NOOP header");
        if (localSlot.HasValue && slot != localSlot.Value)
            throw new WireException("NOOP destination slot mismatch");
        return new NoopFrame(
            slot,
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(4, 4)),
            BinaryPrimitives.ReadUInt32LittleEndian(raw.Slice(8, 4)),
            raw[12]);
    }

    public static byte[]? BuildNoopReply(NoopFrame noop, int peerSlot, uint nowMs)
    {
        if (noop.Stage > 1) return null;
        return EncodeNoop(peerSlot, nowMs, noop.SentAt, (byte)(noop.Stage + 1));
    }

    public static int UpdateRtt(int previousMs, uint nowMs, NoopFrame noop)
    {
        if (noop.Stage == 0) return previousMs;
        int delta = unchecked((int)(nowMs - noop.EchoedAt));
        int total = unchecked(delta + 15 * previousMs);
        int smoothed = total >= 0 ? total / 16 : -((-total) / 16);
        return Math.Clamp(smoothed, 4, 2000);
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
            if ((item.Flags & ~7) != 0 || (item.Flags & 3) == 3)
                throw new WireException("unsupported DATA metadata flags");
            var plain = decrypt(item.Payload);
            NextSequence = unchecked((ushort)(NextSequence + 1));
            int frag = item.Flags & 3;
            bool packed = (item.Flags & 4) != 0;

            if (frag == 1)
            {
                if (fragment != null) throw new WireException("nested fragment start");
                fragment = new MemoryStream();
                fragment.Write(plain);
                fragmentPacked = packed;
                if (fragment.Length > MaxMessage) throw new WireException("assembled message exceeds MaxMessage");
                continue;
            }
            if (fragment != null)
            {
                if (packed != fragmentPacked) throw new WireException("fragment packed-bit mismatch");
                fragment.Write(plain);
                if (fragment.Length > MaxMessage) throw new WireException("assembled message exceeds MaxMessage");
                if (frag != 2) continue;
                plain = fragment.ToArray();
                packed = fragmentPacked;
                fragment.Dispose();
                fragment = null;
                fragmentPacked = false;
            }
            else if (frag == 2)
            {
                throw new WireException("fragment end without start");
            }
            if (plain.Length > MaxMessage) throw new WireException("message exceeds MaxMessage");
            ConsumedSequence = NextSequence;
            if (packed) messages.AddRange(NativeTransport.UnpackMessages(plain));
            else messages.Add(plain);
        }
        return messages;
    }

    public SafeAck BuildAck()
    {
        AckNeeded = false;
        var runs = new List<int>();
        if (pending.Count > 0)
        {
            int maxDelta = 0;
            foreach (ushort seq in pending.Keys)
            {
                int d = NativeTransport.SeqDistance(seq, NextSequence);
                if (d > maxDelta) maxDelta = d;
            }
            int idx = 0;
            bool expectMissing = true;
            while (idx <= maxDelta)
            {
                int runLen = 0;
                while (idx <= maxDelta && pending.ContainsKey(unchecked((ushort)(NextSequence + idx))) != expectMissing)
                {
                    runLen++;
                    idx++;
                }
                runs.Add(runLen);
                expectMissing = !expectMissing;
            }
            if (runs.Count % 2 != 0) runs.RemoveAt(runs.Count - 1);
        }
        return new SafeAck(NextSequence, ConsumedSequence, runs.ToArray());
    }
}

public sealed class SafeSender
{
    public int PeerSlot { get; }
    public int Channel { get; }
    public int Window { get; }
    public ushort Base { get; private set; }
    public ushort NextSequence { get; private set; }

    private readonly Dictionary<ushort, byte[]> pending = [];
    private readonly HashSet<ushort> acknowledged = [];

    public SafeSender(int peerSlot, int channel = 0, int window = 1024)
    {
        if (channel is not (0 or 1) || window is < 1 or >= 32768)
            throw new WireException("invalid SafeSender channel/window");
        PeerSlot = peerSlot;
        Channel = channel;
        Window = window;
    }

    public IReadOnlyList<byte[]> Queue(ReadOnlySpan<byte> plaintext, Func<ReadOnlySpan<byte>, byte[]> encrypt, bool packed = false)
    {
        if (plaintext.IsEmpty) throw new WireException("empty application payload");
        int count = (plaintext.Length + NativeTransport.MaxFragmentPayload - 1) / NativeTransport.MaxFragmentPayload;
        if (count + NativeTransport.SeqDistance(NextSequence, Base) > Window)
            throw new WireException("send window full");

        var result = new byte[count][];
        for (int index = 0; index < count; index++)
        {
            int start = index * NativeTransport.MaxFragmentPayload;
            int len = Math.Min(NativeTransport.MaxFragmentPayload, plaintext.Length - start);
            var chunk = plaintext.Slice(start, len);
            var ciphertext = encrypt(chunk);
            if (ciphertext.Length != len) throw new WireException("stream cipher changed payload length");

            int fragment = count == 1 ? 0 : (index == 0 ? 1 : (index == count - 1 ? 2 : 0));
            byte meta = (byte)(fragment | (packed ? 4 : 0));
            ushort seq = NextSequence;
            var hdr = NativeTransport.PackHeader(NativeTransport.FrameData, PeerSlot, Channel);
            var body = new byte[6 + ciphertext.Length];
            hdr.CopyTo(body, 0);
            BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(3, 2), seq);
            body[5] = meta;
            ciphertext.CopyTo(body, 6);

            var raw = NativeTransport.SealFrame(body);
            pending[seq] = raw;
            NextSequence = unchecked((ushort)(seq + 1));
            result[index] = raw;
        }
        return result;
    }

    public IReadOnlyList<byte[]> QueueMessages(IReadOnlyList<byte[]> messages, Func<ReadOnlySpan<byte>, byte[]> encrypt)
    {
        if (messages.Count == 1) return Queue(messages[0], encrypt, packed: false);
        return Queue(NativeTransport.PackMessages(messages), encrypt, packed: true);
    }

    public byte[] RetryBytes(ushort sequence)
    {
        if (acknowledged.Contains(sequence) || !pending.TryGetValue(sequence, out var raw))
            throw new WireException("sequence is not an unacknowledged pending datagram");
        return raw;
    }

    public IReadOnlyList<(ushort Sequence, byte[] Datagram)> UnackedDatagrams() =>
        pending.Keys
            .Where(s => !acknowledged.Contains(s))
            .OrderBy(s => NativeTransport.SeqDistance(s, Base))
            .Select(s => (s, pending[s]))
            .ToArray();

    public int ApplyAck(SafeAck ack)
    {
        ack.Validate();
        int span = NativeTransport.SeqDistance(NextSequence, Base);
        int decoded = NativeTransport.SeqDistance(ack.DecodedNext, Base);
        int consumed = NativeTransport.SeqDistance(ack.ConsumedNext, Base);
        if (decoded >= 32768 || consumed >= 32768) return 0;
        if (decoded > span || consumed > decoded || decoded + ack.Runs.Sum() > span)
            throw new WireException("ACK claims unsent sequence");

        foreach (ushort seq in pending.Keys)
        {
            if (NativeTransport.SeqDistance(seq, Base) < decoded) acknowledged.Add(seq);
        }
        int offset = decoded;
        for (int index = 0; index < ack.Runs.Length; index++)
        {
            int run = ack.Runs[index];
            if ((index & 1) != 0)
            {
                for (int n = offset; n < offset + run; n++)
                {
                    acknowledged.Add(unchecked((ushort)(Base + n)));
                }
            }
            offset += run;
        }

        int retired = 0;
        foreach (ushort seq in pending.Keys.ToArray())
        {
            if (NativeTransport.SeqDistance(seq, Base) < consumed)
            {
                pending.Remove(seq);
                acknowledged.Remove(seq);
                retired++;
            }
        }
        Base = ack.ConsumedNext;
        return retired;
    }
}

public sealed class PlainReceiver
{
    public int Channel { get; }
    public int LocalSlot { get; }
    public int MaxMessage { get; }
    public ushort NextSequence { get; private set; }
    public bool AckDue { get; private set; }

    public PlainReceiver(int channel, int localSlot = 0, int maxMessage = NativeTransport.DefaultMaxMessage)
    {
        if (channel is not (2 or 3)) throw new WireException("PlainReceiver only supports channels 2 and 3");
        Channel = channel;
        LocalSlot = localSlot;
        MaxMessage = maxMessage;
    }

    public IReadOnlyList<byte[]> Feed(ReadOnlySpan<byte> raw)
    {
        var (kind, slot, channel) = NativeTransport.OpenFrame(raw);
        if (kind != NativeTransport.FrameData || slot != LocalSlot || channel != Channel || raw.Length <= 7)
            throw new WireException("invalid plain DATA direction/channel");
        if (raw[6] != 0 || raw.Length - 7 > MaxMessage)
            throw new WireException("plain DATA must be unfragmented/unpacked and bounded");

        AckDue = false;
        if (Channel == 2)
        {
            ushort seq = BinaryPrimitives.ReadUInt16LittleEndian(raw.Slice(4, 2));
            int delta = NativeTransport.SeqDistance(seq, NextSequence);
            if (delta == 65535)
            {
                AckDue = true;
                return [];
            }
            if (delta >= 32768) return [];
            NextSequence = unchecked((ushort)(seq + 1));
            AckDue = true;
        }
        return [raw[7..].ToArray()];
    }
}
