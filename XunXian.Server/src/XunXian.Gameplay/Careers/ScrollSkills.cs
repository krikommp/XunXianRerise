using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Careers;

public sealed class GhostField
{
    public int SkillId { get; }
    public Vec3F Position { get; }
    public float RadiusMetres { get; }
    public double ExpiresAt { get; }
    public double NextTickAt { get; set; }

    public GhostField(int skillId, Vec3F position, float radiusMetres, double expiresAt, double nextTickAt)
    {
        SkillId = skillId;
        Position = position;
        RadiusMetres = radiusMetres;
        ExpiresAt = expiresAt;
        NextTickAt = nextTickAt;
    }

    public bool TryPulse(double now, Vec3F targetPos, float intervalSeconds)
    {
        if (now >= ExpiresAt || now < NextTickAt) return false;
        NextTickAt += intervalSeconds;
        return Vec3F.DistanceXZ(Position, targetPos) <= RadiusMetres;
    }
}

public static class ScrollSkills
{
    public const int CareerId = 8;
    public static readonly IReadOnlyList<int> CoreSkills = [5004, 5005, 5077];
}
