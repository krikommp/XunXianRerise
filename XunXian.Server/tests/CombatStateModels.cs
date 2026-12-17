using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Combat;

public sealed record BufferedSkill(
    byte[] Body,
    int Target,
    int? Generation,
    int? SoldierActor,
    double? At);

public sealed class TrialCast
{
    public int Target { get; set; }
    public int SkillId { get; set; }
    public double AnnounceAt { get; set; }
    public double StartAt { get; set; }
    public double CostAt { get; set; }
    public double ReleaseAt { get; set; }
    public byte[]? Facing { get; set; }
    public byte[] Packet { get; set; } = [];
    public bool MobileCast { get; set; }
    public double MethodSince { get; set; }
    public bool EntryJump { get; set; }
    public bool Announced { get; set; }
    public bool Started { get; set; }
    public bool Paid { get; set; }
    public double? EndAt { get; set; }
    public double? SwordGainAt { get; set; }
    public int SwordCost { get; set; }
    public int? PhysicalPercent { get; set; }
    public int SwordStep { get; set; }
    public int DashBranch { get; set; }
    public HashSet<int> SwordTargets { get; } = [];
    public Vec3F? Origin { get; set; }
    public int MeleeIndex { get; set; }
    public bool MeleeLucky { get; set; }
    public int MeleeHits { get; set; }
    public bool JumpChecked { get; set; }
    public bool BoneBranch { get; set; }
    public bool WindBoost { get; set; }
    public bool Lucky { get; set; }
    public double? SealAt { get; set; }
    public bool ConsumeSeal { get; set; }
    public int? SpellPercent { get; set; }
    public int? Generation { get; set; }
    public BufferedSkill? NextSkillTask { get; set; }
    public bool MotionBlocked { get; set; }
    public GroundAim? Aim { get; set; }
    public int CriticalBranch { get; set; }
    public double CastSkip { get; set; }
    public int SoldierActor { get; set; }
    public double? ContactEndAt { get; set; }
}

public sealed record TrialImpact(
    double At,
    int Target,
    int SkillId,
    int Generation,
    int? Luck = null,
    int? MeleePercent = null,
    int? SpellPercent = null,
    bool? SoldierMarked = null,
    int Stage = 0,
    double Knockdown = 0,
    int LaunchHeight = 0,
    bool Boosted = false,
    int CriticalBranch = 0,
    bool Lucky = false,
    int SoldierActor = 0) : IComparable<TrialImpact>
{
    public int CompareTo(TrialImpact? other)
    {
        if (other is null) return 1;
        int cmp = At.CompareTo(other.At);
        if (cmp != 0) return cmp;
        cmp = Target.CompareTo(other.Target);
        if (cmp != 0) return cmp;
        cmp = SkillId.CompareTo(other.SkillId);
        if (cmp != 0) return cmp;
        return Generation.CompareTo(other.Generation);
    }
}

public sealed class SummonedSoldier
{
    public int Actor { get; init; }
    public double Expires { get; set; }
    public (int Kind, int Id)? Target { get; set; }
    public double? Release { get; set; }
    public double Ready { get; set; }
    public bool Marked { get; set; }
    public float FollowDistance { get; set; }
    public bool Following { get; set; }
    public bool Fighting { get; set; } = true;
    public int SummonKey { get; set; }
    public int AttackIndex { get; set; }
    public int Heading { get; set; }
    public bool Moved { get; set; }
    public int BaseHealth { get; set; }
    public int Health { get; set; }
    public Dictionary<int, (int Serial, double Deadline)> Effects { get; } = [];
    public int Serial { get; set; }
}
