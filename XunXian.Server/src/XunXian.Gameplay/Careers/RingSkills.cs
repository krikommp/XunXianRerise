using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Gameplay.Careers;

public sealed class RingFlight
{
    public int SkillId { get; }
    public SkillFlight Flight { get; }
    public int BounceCount { get; set; }
    public int MaxBounces { get; }

    public RingFlight(int skillId, SkillFlight flight, int maxBounces)
    {
        SkillId = skillId;
        Flight = flight;
        MaxBounces = maxBounces;
    }

    public bool CanBounce => BounceCount < MaxBounces;

    public bool TryBounce(Vec3F nextTarget)
    {
        if (!CanBounce) return false;
        BounceCount++;
        Flight.Aim(nextTarget);
        return true;
    }
}

public static class RingSkills
{
    public const int CareerId = 10;
    public static readonly IReadOnlyList<int> CoreSkills = [3095, 3099, 3101, 3110, 3111, 3113, 3121];
}
