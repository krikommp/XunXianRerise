namespace XunXian.Gameplay.Careers;

public sealed record RangedBoltSpec(int SkillId, int EffectGroup, int DurationSeconds, float RangeMetres);

public static class RangedSkills
{
    public const int CareerId = 3;
    public static readonly IReadOnlyList<int> CoreSkills = [3001, 3002, 3003, 3004];

    public static bool TryApplyBoltEffect(
        IDictionary<int, (int Serial, double Deadline)> targetEffects,
        int effectGroup,
        int serial,
        double now,
        int durationSeconds)
    {
        if (durationSeconds <= 0) return false;
        targetEffects[effectGroup] = (serial, now + durationSeconds);
        return true;
    }

    public static bool InRangeAndApplyBolt(
        RangedBoltSpec spec,
        float distanceMetres,
        IDictionary<int, (int Serial, double Deadline)> targetEffects,
        int serial,
        double now) =>
        distanceMetres <= spec.RangeMetres
        && TryApplyBoltEffect(targetEffects, spec.EffectGroup, serial, now, spec.DurationSeconds);
}
