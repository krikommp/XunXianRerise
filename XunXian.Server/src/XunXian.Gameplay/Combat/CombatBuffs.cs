namespace XunXian.Gameplay.Combat;

public readonly record struct BuffMethodProfile(int Career, int StarterSkill, int StateMethodIndex);

public sealed record CompiledBuffRank(int Rank, int StateGroup, int Cost, int DurationSeconds);

public sealed record CompiledBuffSkill(
    int SkillId,
    BuffMethodProfile Profile,
    int ResourceAttribute,
    int CooldownSeconds,
    double PaidAtSeconds,
    double HitAtSeconds,
    double TotalDurationSeconds,
    IReadOnlyList<CompiledBuffRank> Ranks,
    (int Interval, int Amount)? ManaPulse = null,
    (int Capacity, int Scale)? ShieldSpec = null,
    int FreeStaminaPercent = 0);

public static class CombatBuffCatalog
{
    public static readonly IReadOnlyDictionary<int, BuffMethodProfile> BuffMethods =
        new Dictionary<int, BuffMethodProfile>
        {
            [2023] = new(1, 2015, 0),
            [2025] = new(1, 2015, 1),
            [2038] = new(1, 2015, 0),
            [3110] = new(10, 3095, 0),
            [3111] = new(10, 3095, 2),
            [4036] = new(5, 4014, 2),
            [4019] = new(6, 4001, 2),
            [4047] = new(6, 4001, 0),
            [4068] = new(9, 4071, 1),
            [4074] = new(9, 4071, 0),
            [4080] = new(9, 4071, 2),
        };

    public static int ResourceAttributeForCareer(int career) =>
        career == 1 ? 9 : career == 10 ? 25 : 8;
}
