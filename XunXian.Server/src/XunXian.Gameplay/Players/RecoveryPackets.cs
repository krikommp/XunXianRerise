using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

internal static class RecoveryPackets
{
    internal static byte[] Attribute(int index, int value)
    {
        var data = new byte[8];
        data[0] = 0x71;
        data[1] = 0xb6;
        WriteUInt16LittleEndian(data.AsSpan(2), checked((ushort)index));
        WriteInt32LittleEndian(data.AsSpan(4), value);
        return data;
    }

    internal static byte[] Ratio(ushort actor, byte flag, ushort percentage)
    {
        var data = new byte[19];
        data[0] = 0x71;
        data[1] = 0x85;
        WriteUInt16LittleEndian(data.AsSpan(2), actor);
        data[4] = flag;
        WriteUInt16LittleEndian(data.AsSpan(5), percentage);
        return data;
    }
}
