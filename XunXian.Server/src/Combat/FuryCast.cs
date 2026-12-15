namespace Server;

public sealed class StateSlots
{
    public int Cursor { get; private set; }
    public int? Next(IReadOnlySet<int> occupied)
    {
        for (int i=0;i<100;i++)
        {
            Cursor = Cursor%100+1;
            if (!occupied.Contains(Cursor)) return Cursor;
        }
        return null;
    }
}

public sealed record FurySeal(int Group,int Serial,double Until,double AnimationEnd);

public sealed class FuryCast(FurySkill skill,double start)
{
    public bool Paid { get; private set; }
    public bool Interrupted { get; private set; }
    public FurySeal? Seal { get; private set; }

    public string Advance(double now, Func<bool> eligible, Func<int,bool> apply,
        StateSlots slots,IReadOnlySet<int> occupied,RageClock clock)
    {
        if (Interrupted) return "interrupted";
        if (Seal != null) return "released";
        if (!Paid)
        {
            if (now < start+skill.CostDelay) return "waiting";
            if (!eligible()) { Interrupted=true; return "interrupted"; }
            if (!apply(skill.Immediate)) return "deferred";
            Paid=true;
        }
        if (now < start+skill.ReleaseDelay) return "paid";
        if (slots.Next(occupied) is not int serial) throw new InvalidOperationException("player state table full");
        clock.StartFury(now+skill.Interval,skill.Interval,skill.Gain);
        Seal=new(skill.Group,serial,now+skill.Duration,start+skill.Animation);
        return "released";
    }
}
