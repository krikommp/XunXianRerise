using static System.Buffers.Binary.BinaryPrimitives;

namespace Server;

public sealed class SkillCooldowns
{
    private readonly List<(ushort Group,double Deadline)> active = [];
    public bool Contains(ushort group) => active.Any(item=>item.Group==group);

    public bool Announce(ushort group,uint duration,double due,double now,int available,out byte[]? packet)
    {
        packet=null;
        if (now+1e-8<due || available<3 || Contains(group)) return false;
        if (group!=0)
        {
            active.Add((group,now+duration));
            packet=Encode(group,true,duration);
        }
        return true;
    }

    public byte[][] Expire(double now,int available)
    {
        List<byte[]> packets=[];
        for (int i=0;i<active.Count && packets.Count<available;)
        {
            var entry=active[i];
            if (now+1e-8<entry.Deadline) { i++; continue; }
            packets.Add(Encode(entry.Group,false,0));
            active.RemoveAt(i);
        }
        return packets.ToArray();
    }

    private static byte[] Encode(ushort group,bool start,uint duration)
    {
        var bytes=new byte[13];
        bytes[0]=0x71; bytes[1]=0xbf; bytes[2]=(byte)(start?1:0);
        WriteUInt16LittleEndian(bytes.AsSpan(3),group);
        WriteUInt32LittleEndian(bytes.AsSpan(5),duration);
        WriteUInt32LittleEndian(bytes.AsSpan(9),duration);
        return bytes;
    }
}
