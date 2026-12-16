using XunXian.Protocol;

namespace Server;

public sealed class SkillCooldowns
{
    private readonly List<(ushort Group,double Deadline)> active = [];
    public bool Contains(ushort group) => active.Any(item=>item.Group==group);

    public bool Announce(ushort group,uint duration,double due,double now,int available,out SkillCooldown? notice)
    {
        notice=null;
        if (now+1e-8<due || available<3 || Contains(group)) return false;
        if (group!=0)
        {
            active.Add((group,now+duration));
            notice=new(true,group,duration,duration);
        }
        return true;
    }

    public SkillCooldown[] Expire(double now,int available)
    {
        List<SkillCooldown> notices=[];
        for (int i=0;i<active.Count && notices.Count<available;)
        {
            var entry=active[i];
            if (now+1e-8<entry.Deadline) { i++; continue; }
            notices.Add(new(false,entry.Group,0,0));
            active.RemoveAt(i);
        }
        return notices.ToArray();
    }
}
