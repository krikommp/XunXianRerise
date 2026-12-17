using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Careers;

public sealed class ThunderSeed
{
    public int CasterId { get; }
    public int TargetId { get; }
    public Vec3F Position { get; }
    public double ExpiresAt { get; }
    public int Damage { get; }

    public ThunderSeed(int casterId, int targetId, Vec3F position, double expiresAt, int damage)
    {
        CasterId = casterId;
        TargetId = targetId;
        Position = position;
        ExpiresAt = expiresAt;
        Damage = damage;
    }

    public bool IsExpired(double now) => now >= ExpiresAt;

    public int? TryDetonate(Vec3F targetPos, float radiusMetres, double now)
    {
        if (IsExpired(now)) return null;
        return Vec3F.DistanceXZ(Position, targetPos) <= radiusMetres ? Damage : null;
    }
}

public static class MirrorSkills
{
    public const int CareerId = 6;
    public static readonly IReadOnlyList<int> CoreSkills = [4001, 4002, 4010, 4012, 4019, 4047, 4097];
}
