namespace Server;

public readonly record struct LootItem(int Template,int Count)
{
    public const int Money=0xff01;
}

// trial_combat.collect: recipient is the GBK string 您.
internal static class LootPackets
{
    internal static byte[] Received(int template,int count)
    {
        using var stream=new MemoryStream();
        using var w=new BinaryWriter(stream);
        w.Write(new byte[]{0x71,0xff,6,4,1});
        w.Write(1013);
        w.Write(new byte[]{3,2,0xc4,0xfa,1});
        w.Write(template);
        w.Write((byte)1);
        w.Write(count);
        return stream.ToArray();
    }
    internal static byte[] Remove(ushort target,int slot)
    {
        byte[] bytes=[0x71,0x8d,0,0,checked((byte)slot),0,0,0,0,0];
        System.Buffers.Binary.BinaryPrimitives.WriteUInt16LittleEndian(bytes.AsSpan(2),target);
        return bytes;
    }
}
