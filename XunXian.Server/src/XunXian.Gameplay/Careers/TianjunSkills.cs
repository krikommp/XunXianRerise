using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Careers;

public sealed class CharmFlight
{
    public int SkillId { get; }
    public SkillFlight Flight { get; }
    public int TargetId { get; }

    public CharmFlight(int skillId, SkillFlight flight, int targetId)
    {
        SkillId = skillId;
        Flight = flight;
        TargetId = targetId;
    }
}

public sealed record BannerSpec(int SkillId, float RadiusMetres, int DurationSeconds, int IntervalSeconds, int BuffGroup);

public sealed class Banner
{
    public BannerSpec Spec { get; }
    public Vec3F Position { get; }
    public double ExpiresAt { get; }
    public double NextPulseAt { get; set; }

    public Banner(BannerSpec spec, Vec3F position, double expiresAt, double nextPulseAt)
    {
        Spec = spec;
        Position = position;
        ExpiresAt = expiresAt;
        NextPulseAt = nextPulseAt;
    }
}

public sealed record GroundPulse(int SkillId, Vec3F Position, float RadiusMetres, double DueAt);

public static class TianjunSkills
{
    public const int CareerId = 9;
    public static readonly IReadOnlyList<int> CoreSkills = [4068, 4071, 4074, 4078, 4080];

    public static int HealthBonus(CombatEffectContext context, IEnumerable<int> activeGroups) =>
        CombatEffectMath.Modifier(context, activeGroups, 0, 1);
}
