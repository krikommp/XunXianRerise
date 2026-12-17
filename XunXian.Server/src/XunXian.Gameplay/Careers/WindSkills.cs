using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Careers;

public sealed class WindTrap
{
    public int SkillId { get; }
    public Vec3F Position { get; }
    public float RadiusMetres { get; }
    public double ExpiresAt { get; }
    public bool Triggered { get; set; }

    public WindTrap(int skillId, Vec3F position, float radiusMetres, double expiresAt)
    {
        SkillId = skillId;
        Position = position;
        RadiusMetres = radiusMetres;
        ExpiresAt = expiresAt;
    }

    public bool TryTrigger(Vec3F targetPos, double now)
    {
        if (Triggered || now >= ExpiresAt) return false;
        if (Vec3F.DistanceXZ(Position, targetPos) > RadiusMetres) return false;
        Triggered = true;
        return true;
    }
}

public static class WindSkills
{
    public const int CareerId = 2;
    public static readonly IReadOnlyList<int> CoreSkills = [2003, 2004, 2032];
}
