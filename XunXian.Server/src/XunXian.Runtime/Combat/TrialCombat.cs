using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;

namespace XunXian.Runtime.Combat;

public sealed record DamageState(int Group, int DurationSeconds, int ChancePercent);

public sealed record DamageCycle(int IntervalSeconds, int Ticks, int DamagePerTick, bool Percent = false);

public sealed record RecoveryPulse(int IntervalSeconds, int Amount, bool Percent = false);

public sealed record NpcShield(int Capacity, int DurationSeconds, int MarkerGroup);

public sealed record SummonLink(int SummonSkillId, int MaxActive, int LifetimeSeconds);

public sealed record Crystal(int TemplateId, int MaxHealth, int RespawnSeconds);

public sealed record MeleeStage(int Index, int Percent, double OffsetSeconds);

public sealed record MeleeCombo(int SkillId, IReadOnlyList<MeleeStage> Stages);

public sealed record SealChain(int TriggerSkillId, int SealGroup, int ConsumeSkillId, int BonusPercent);

public sealed record FurySkillSpec(int SkillId, int Cost, int CooldownSeconds);

public sealed record SoldierSpec(int TemplateId, int Health, int Attack, float FollowDistance);

public sealed record CombatLevelStats(int Level, int Health, int Mana, int Attack, int Defense);

public sealed record SlowSpec(int Group, int FactorBasisPoints, int DurationSeconds);

public sealed record RegenerationSpec(int Group, int IntervalSeconds, int Amount, int Ticks, bool Percent = false);

public sealed record TrialSkill(
    int SkillId,
    int CooldownSeconds,
    float RangeMetres,
    int BaseAmount,
    int ResourceCost,
    int DamageKind,
    double CostAtSeconds,
    double HitAtSeconds,
    double RecoverySeconds,
    double TotalSeconds,
    int ResourceAttribute = 8,
    IReadOnlyList<(int Amount, int Cost)>? HigherRanks = null);

public sealed class TrialCombatEngine
{
    public const int SummonSkillId = 5006;
    public const float StepSeconds = 0.04f;

    public TableManager Manager { get; }
    public SkillCatalog Catalog { get; }
    public CombatEffectContext Effects { get; }
    public Dictionary<int, TrialSkill> Skills { get; } = [];
    public Dictionary<(int Career, int SkillId), int> Requirements { get; } = [];
    public Dictionary<int, (UnitHit Normal, UnitHit Lucky)> Units { get; } = [];
    public Dictionary<(int SkillId, int Rank), CombatEffectSpec> Buffs { get; } = [];
    public ImpactQueue<TrialImpact> Impacts { get; } = new();

    public TrialCombatEngine(TableManager manager)
    {
        Manager = manager;
        Catalog = new SkillCatalog(manager);
        Effects = new CombatEffectContext(manager);
    }

    public int ResolveSkillCost(int skillId, int rank, IEnumerable<int> activeStates)
    {
        if (!Skills.TryGetValue(skillId, out var skill))
            throw new KeyNotFoundException($"unknown trial skill {skillId}");
        int baseCost = rank > 1 && skill.HigherRanks != null && rank - 2 < skill.HigherRanks.Count
            ? skill.HigherRanks[rank - 2].Cost
            : skill.ResourceCost;
        return CombatEffectMath.AdjustedManaCost(Effects, activeStates, baseCost);
    }

    public void ScheduleImpact(TrialImpact impact)
    {
        Impacts.Add(new ImpactKey(impact.At, impact.Target, impact.SkillId, impact.Generation), impact);
    }

    public IReadOnlyList<TrialImpact> DrainImpactsThrough(double now)
    {
        var due = new List<TrialImpact>();
        while (Impacts.Count > 0 && Impacts.PeekFirst().At <= now + CombatEffectMath.ContactEpsilon)
        {
            due.Add(Impacts.PopFirst());
        }
        return due;
    }
}
