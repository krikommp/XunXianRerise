namespace XunXian.Gameplay.Careers;

public sealed record SoulHealing(int SkillId, int BaseAmount, int IntervalSeconds, int Ticks, int StanceGroup = 0);

public static class SoulSkills
{
    public const int CareerId = 7;
    public static readonly IReadOnlyList<int> CoreSkills = [5033, 5047];

    public static int ActiveStance(IReadOnlyDictionary<int, (int Serial, double Deadline)> effects, IEnumerable<int> stanceGroups, double now)
    {
        foreach (int g in stanceGroups)
        {
            if (effects.TryGetValue(g, out var entry) && entry.Deadline > now)
                return g;
        }
        return 0;
    }

    public static int ComputeHealAmount(SoulHealing healing, bool stanceActive) =>
        stanceActive ? healing.BaseAmount * 120 / 100 : healing.BaseAmount;
}
