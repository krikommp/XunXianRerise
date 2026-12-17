using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Combat;

public sealed record LinePath(
    float Reach,
    float Speed,
    int Interval,
    float Radius,
    int Limit,
    bool Selected,
    float? FinalRadius,
    bool FinalSelected,
    bool Returns);

public sealed class LineShot
{
    public int SkillId { get; }
    public Vec3F Start { get; }
    public Vec3F Direction { get; }
    public double Launched { get; }
    public bool Lucky { get; }
    public LinePath Path { get; }
    public int? SpellPercent { get; set; }
    public int NextStep { get; set; }
    public float Progress { get; set; }
    public HashSet<int> Hits { get; } = [];
    public bool Boosted { get; set; }
    public bool Returning { get; set; }
    public int Stage { get; set; }
    public (int Kind, int Id)? LockedTarget { get; set; }
    public int SoldierActor { get; set; }

    public LineShot(int skillId, Vec3F start, Vec3F direction, double launched, bool lucky, LinePath path)
    {
        SkillId = skillId;
        Start = start;
        Direction = direction;
        Launched = launched;
        Lucky = lucky;
        Path = path;
    }
}

public sealed record UnitHit(
    int Placement,
    IReadOnlyList<int> Delays,
    float Radius,
    int Limit,
    int? DispelCategory = null);

public sealed record GroundAim(
    Vec3F Position,
    int Navigation,
    float Size = 0f,
    int Generation = 0,
    int Health = 1);

public sealed class ActiveUnit
{
    public int SkillId { get; }
    public UnitHit Spec { get; }
    public Vec3F Origin { get; }
    public double First { get; }
    public int Target { get; }
    public int Generation { get; }
    public int? SpellPercent { get; }
    public int Step { get; set; }
    public int CriticalBranch { get; set; }
    public bool Lucky { get; set; }

    public ActiveUnit(
        int skillId,
        UnitHit spec,
        Vec3F origin,
        double first,
        int target,
        int generation,
        int? spellPercent)
    {
        SkillId = skillId;
        Spec = spec;
        Origin = origin;
        First = first;
        Target = target;
        Generation = generation;
        SpellPercent = spellPercent;
    }
}

public static class CombatUnitProfiles
{
    public static readonly HashSet<int> GroundSkills =
    [
        5017, 5018, 5019, 5043, 5049, 5078, 4102, 4037, 3061, 4010, 4012, 4078, 3101
    ];
}
