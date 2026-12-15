namespace XunXian.Gameplay.Careers;

public sealed record FireSkillProfile(int SkillId, int StarterSkill, int CareerId, int MethodIndex, bool PeriodicBurn = false);

public static class FireSkills
{
    public const int CareerId = 5;

    public static readonly IReadOnlyList<FireSkillProfile> Profiles =
    [
        new(4015, 4014, CareerId, 0),
        new(4016, 4014, CareerId, 1, PeriodicBurn: true),
        new(4017, 4014, CareerId, 2),
        new(4034, 4014, CareerId, 0, PeriodicBurn: true),
        new(4035, 4014, CareerId, 1),
    ];

    public static int ComputeBurnDamage(int baseDamage, int stacks, int amplifyPerStackPercent = 15) =>
        baseDamage * (100 + Math.Max(0, stacks) * amplifyPerStackPercent) / 100;
}
