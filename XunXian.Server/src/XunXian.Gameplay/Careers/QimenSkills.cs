using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Careers;

public sealed record OrbSpec(int SkillId, float RadiusMetres, int DurationSeconds, int IntervalSeconds);

public sealed class WaterOrb
{
    public OrbSpec Spec { get; }
    public Vec3F Position { get; }
    public double ExpiresAt { get; }
    public double NextTickAt { get; set; }

    public WaterOrb(OrbSpec spec, Vec3F position, double expiresAt, double nextTickAt)
    {
        Spec = spec;
        Position = position;
        ExpiresAt = expiresAt;
        NextTickAt = nextTickAt;
    }

    public bool TryPulse(double now)
    {
        if (now >= ExpiresAt || now < NextTickAt) return false;
        NextTickAt += Spec.IntervalSeconds;
        return true;
    }
}

public sealed record SoldierOrder(int SkillId, int TargetId, int Generation, double IssuedAt);

public sealed record SoldierSkill(int SkillId, int CooldownSeconds, float RangeMetres, int DamagePercent);

public static class QimenSkills
{
    public const int CareerId = 4;
    public static readonly IReadOnlyList<int> CoreSkills = [3005, 3021, 3061, 3090];

    public static bool FishMarked(IReadOnlyDictionary<int, (int Serial, double Deadline)> effects, int fishGroup, double now) =>
        effects.TryGetValue(fishGroup, out var entry) && entry.Deadline > now;

    public static bool CanOrder(bool hasSoldier, int skillId, IReadOnlyDictionary<int, double> cooldowns, double now) =>
        hasSoldier && (!cooldowns.TryGetValue(skillId, out double readyAt) || now >= readyAt);

    public static SoldierOrder? TryIssueOrder(
        bool hasSoldier,
        SoldierSkill skill,
        int targetId,
        int generation,
        IDictionary<int, double> cooldowns,
        double now)
    {
        if (!hasSoldier || (cooldowns.TryGetValue(skill.SkillId, out double readyAt) && now < readyAt)) return null;
        cooldowns[skill.SkillId] = now + skill.CooldownSeconds;
        return new SoldierOrder(skill.SkillId, targetId, generation, now);
    }
}
