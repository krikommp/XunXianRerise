using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Careers;

public sealed class Charge
{
    public int SkillId { get; }
    public Vec3F Origin { get; }
    public Vec3F Destination { get; }
    public double ReadyAt { get; }

    public Charge(int skillId, Vec3F origin, Vec3F destination, double readyAt)
    {
        SkillId = skillId;
        Origin = origin;
        Destination = destination;
        ReadyAt = readyAt;
    }
}

public sealed record ThunderSpec(int SkillId, int ChainCount, float RadiusMetres, int DamagePercent);

public static class WarriorSkills
{
    public const int CareerId1 = 1;
    public const int CareerId2 = 2;
    public static readonly IReadOnlyList<int> CoreSkills = [2003, 2004, 2015, 2023, 2025, 2032, 2038];

    public static IReadOnlyList<int> SelectThunderChain(
        ThunderSpec spec,
        Vec3F origin,
        IEnumerable<(int TargetId, Vec3F Position)> candidates) =>
        candidates
            .Where(c => Vec3F.DistanceXZ(origin, c.Position) <= spec.RadiusMetres)
            .OrderBy(c => Vec3F.DistanceXZ(origin, c.Position))
            .Take(spec.ChainCount)
            .Select(c => c.TargetId)
            .ToArray();
}
