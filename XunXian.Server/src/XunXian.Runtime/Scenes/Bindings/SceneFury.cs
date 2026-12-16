using XunXian.Protocol;

namespace Server;

public sealed partial class SavedScene
{
    public SkillCooldown[] ExpireCooldowns(SceneMember member,double now,int available)
    {
        Check(member);
        return member.Cooldowns.Expire(now,available);
    }
}

public sealed record FuryStep(string Status, FurySeal? Seal, RageReceipt? Payment);

// A pending cast belongs to a single entry generation. The caller supplies the occupied state slots.
public sealed class SceneFury
{
    private readonly SceneMember member;
    private readonly FuryEligibility eligibility;
    private readonly FuryCast cast;
    private readonly FurySkill skill;
    private readonly double announceAt;
    private bool announced;

    public bool Announce(double now,int available,out SkillCooldown? packet)
    {
        member.Owner.Revision(member);
        packet=null;
        if (announced) return true;
        announced=member.Cooldowns.Announce(checked((ushort)skill.CooldownGroup),checked((uint)skill.Cooldown),announceAt,now,available,out packet);
        return announced;
    }
    private readonly ushort actor;
    private readonly ulong operation;
    public RageReceipt? LastPayment { get; private set; }

    public SceneFury(SceneMember member, ushort actor, ulong operation, FurySkill skill, FuryEligibility eligibility, double start)
    {
        this.member = member;
        this.actor = actor;
        this.operation = operation;
        this.eligibility = eligibility;
        this.skill = skill;
        announceAt = start;
        cast = new(skill,start);
    }

    public FuryStep Advance(double now, int capacity, Func<ulong,bool> canReceive, IReadOnlySet<int> occupied)
    {
        var scene = member.Owner;
        var revision = scene.Revision(member);
        LastPayment = null;
        if (!announced) return new("awaiting_announcement",null,null);
        bool Pay(int amount)
        {
            LastPayment = scene.ChangeRage(member,revision,operation,actor,amount,capacity,canReceive);
            return LastPayment.Result.StartsWith("OK ",StringComparison.Ordinal);
        }
        var status = cast.Advance(now,()=>eligibility.Allows(scene.Snapshot(member)),Pay,member.Slots,occupied,member.Rage);
        return new(status,cast.Seal,LastPayment);
    }
}
