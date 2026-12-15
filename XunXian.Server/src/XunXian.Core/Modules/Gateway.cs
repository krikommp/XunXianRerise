using System.Buffers.Binary;

namespace Server;

public static class Gateway
{
    public enum Error { Address, Frame, Payload }

    public sealed class GatewayException : Exception
    {
        public Error Reason { get; }
        public GatewayException(Error reason) : base(reason.ToString()) => Reason = reason;
    }

    internal static byte Checksum(ReadOnlySpan<byte> data)
    {
        uint value = 0;
        for (int i = 0; i < data.Length; i++)
            value ^= (uint)data[i] << ((i % 4) * 8);
        uint t = value & 255;
        for (int i = 0; i < 8; i++)
            t = (t >> 1) ^ ((t & 1) != 0 ? 0xedb88320u : 0u);
        value ^= t;
        return unchecked((byte)(value ^ (value >> 8) ^ (value >> 16) ^ (value >> 24)));
    }

    public static byte[] SceneText(byte kind, int talk, int value)
    {
        byte[] data = { 0x71, 0xff, kind, 2, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0 };
        BinaryPrimitives.WriteInt32LittleEndian(data.AsSpan(5), talk);
        BinaryPrimitives.WriteInt32LittleEndian(data.AsSpan(10), value);
        return data;
    }

    public readonly record struct Delivery(ReadOnlyMemory<byte>? Payload, bool AckDue);

    public sealed class Plain
    {
        private readonly ushort address;
        private readonly byte channel;
        private readonly int limit;
        internal ushort Next { get; set; }

        public Plain(ushort slot, byte channel, int limit)
        {
            if (slot >= 8192 || channel is not (2 or 3)) throw new GatewayException(Error.Address);
            ArgumentOutOfRangeException.ThrowIfNegative(limit);
            address = (ushort)((slot << 3) | channel);
            this.channel = channel;
            this.limit = limit;
        }

        public byte[] Encode(ushort seq, ReadOnlySpan<byte> data)
        {
            if (data.IsEmpty || data.Length > limit) throw new GatewayException(Error.Payload);
            byte[] raw = new byte[checked(7 + data.Length)];
            raw[1] = 6;
            BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(2), address);
            BinaryPrimitives.WriteUInt16LittleEndian(raw.AsSpan(4), seq);
            data.CopyTo(raw.AsSpan(7));
            raw[0] = Checksum(raw.AsSpan(1));
            return raw;
        }

        // The delivered payload is a view into the caller's datagram.
        public Delivery Feed(ReadOnlyMemory<byte> datagram)
        {
            var raw = datagram.Span;
            if (raw.Length <= 7 || raw.Length - 7 > limit || (raw[1] & 15) != 6 ||
                BinaryPrimitives.ReadUInt16LittleEndian(raw[2..]) != address || raw[6] != 0 ||
                Checksum(raw[1..]) != raw[0])
                throw new GatewayException(Error.Frame);
            if (channel == 2)
            {
                ushort seq = BinaryPrimitives.ReadUInt16LittleEndian(raw[4..]);
                ushort delta = unchecked((ushort)(seq - Next));
                if (delta >= 32768) return new Delivery(null, delta == ushort.MaxValue);
                Next = unchecked((ushort)(seq + 1));
            }
            return new Delivery(datagram[7..], channel == 2);
        }
    }
}
