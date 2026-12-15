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

public sealed record ActivePeriodicCycle(
    int TargetId,
    int SkillId,
    DamageCycle Cycle,
    double NextTickAt,
    int RemainingTicks);

public sealed record ActiveRegenCycle(
    int TargetId,
    RegenerationSpec Spec,
    double NextTickAt,
    int RemainingTicks);

public sealed record ImpactResolution(
    bool Rejected,
    int RawDamage,
    int AbsorbedByShield,
    int HealthLost,
    bool ShieldBroken);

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
    public Dictionary<int, SealChain> SealChains { get; } = [];
    public Dictionary<int, MeleeCombo> MeleeCombos { get; } = [];
    public ImpactQueue<TrialImpact> Impacts { get; } = new();
    public List<ActivePeriodicCycle> PeriodicDamage { get; } = [];
    public List<ActiveRegenCycle> PeriodicRegen { get; } = [];
    public Dictionary<int, SummonedSoldier> Soldiers { get; } = [];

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

    public int ResolveSkillBaseAmount(int skillId, int rank)
    {
        if (!Skills.TryGetValue(skillId, out var skill))
            throw new KeyNotFoundException($"unknown trial skill {skillId}");
        return rank > 1 && skill.HigherRanks != null && rank - 2 < skill.HigherRanks.Count
            ? skill.HigherRanks[rank - 2].Amount
            : skill.BaseAmount;
    }

    public TrialCast StartCast(int targetId, int skillId, double now, int generation = 0, bool consumeSeal = false)
    {
        if (!Skills.TryGetValue(skillId, out var skill))
            throw new KeyNotFoundException($"unknown trial skill {skillId}");
        var cast = new TrialCast
        {
            Target = targetId,
            SkillId = skillId,
            AnnounceAt = now,
            StartAt = now,
            CostAt = now + skill.CostAtSeconds,
            ReleaseAt = now + skill.HitAtSeconds,
            EndAt = CombatRules.FinishAt(now, null, now, skill.TotalSeconds, 0, now + skill.HitAtSeconds),
            Generation = generation,
            ConsumeSeal = consumeSeal,
        };
        return cast;
    }

    public bool StepCast(
        TrialCast cast,
        int rank,
        ref int currentResource,
        IReadOnlyList<int> activeStates,
        double now,
        out TrialImpact? releasedImpact)
    {
        releasedImpact = null;
        if (!cast.Paid && now + CombatEffectMath.ContactEpsilon >= cast.CostAt)
        {
            int cost = ResolveSkillCost(cast.SkillId, rank, activeStates);
            if (currentResource < cost) return false;
            currentResource -= cost;
            cast.Paid = true;
        }

        if (!cast.Started && cast.Paid && now + CombatEffectMath.ContactEpsilon >= cast.ReleaseAt)
        {
            cast.Started = true;
            releasedImpact = new TrialImpact(
                cast.ReleaseAt,
                cast.Target,
                cast.SkillId,
                cast.Generation ?? 0,
                MeleePercent: cast.PhysicalPercent,
                SpellPercent: cast.SpellPercent,
                Boosted: cast.ConsumeSeal,
                CriticalBranch: cast.CriticalBranch,
                Lucky: cast.Lucky,
                SoldierActor: cast.SoldierActor);
            ScheduleImpact(releasedImpact);
        }
        return true;
    }

    public ImpactResolution ResolveImpact(
        TrialImpact impact,
        int casterPower,
        int casterLevel,
        int targetDefense,
        int targetLevel,
        ref int targetHp,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> casterEffects,
        IReadOnlyDictionary<int, (int Serial, double Deadline)> targetEffects,
        ShieldBalance? shield = null)
    {
        var channels = CombatEffectMath.DamageChannels(Effects, targetEffects, impact.At);
        if (!channels.HasValue)
            return new ImpactResolution(Rejected: true, 0, 0, 0, false);

        var skill = Skills[impact.SkillId];
        bool isSpell = skill.DamageKind != 0;
        if ((isSpell && !channels.Value.Spell) || (!isSpell && !channels.Value.Physical))
            return new ImpactResolution(Rejected: true, 0, 0, 0, false);

        int bonus = CombatEffectMath.IncomingBonus(Effects, targetEffects.Keys, casterEffects.Keys);
        if (impact.Boosted && SealChains.TryGetValue(impact.SkillId, out var chain))
        {
            bonus += chain.BonusPercent * 100;
        }

        var part = new DamagePart(
            casterPower,
            skill.BaseAmount,
            impact.MeleePercent ?? impact.SpellPercent ?? 100,
            targetDefense,
            LevelFactor: 10,
            CriticalChance: 0);
        var hit = new SkillHit(
            casterLevel,
            impact.Luck ?? 0,
            Physical: isSpell ? null : part,
            Spell: isSpell ? part : null,
            OutputBonus: bonus);
        int rawDamage = hit.ResolveTotal();
        int remainingAfterShield = shield != null ? shield.AbsorbPrimary(rawDamage) : rawDamage;
        int absorbed = rawDamage - remainingAfterShield;
        int actualLost = Math.Min(targetHp, remainingAfterShield);
        targetHp -= actualLost;
        return new ImpactResolution(false, rawDamage, absorbed, actualLost, shield?.Broken ?? false);
    }

    public void SchedulePeriodicDamage(int targetId, int skillId, DamageCycle cycle, double startAt)
    {
        PeriodicDamage.Add(new ActivePeriodicCycle(targetId, skillId, cycle, startAt + cycle.IntervalSeconds, cycle.Ticks));
    }

    public IReadOnlyList<(int TargetId, int SkillId, int Damage)> TickPeriodicDamage(double now, Func<int, int> getMaxHp)
    {
        var hits = new List<(int, int, int)>();
        for (int i = PeriodicDamage.Count - 1; i >= 0; i--)
        {
            var entry = PeriodicDamage[i];
            if (entry.NextTickAt > now + CombatEffectMath.ContactEpsilon) continue;
            int dmg = entry.Cycle.Percent
                ? Math.Max(1, (int)((long)getMaxHp(entry.TargetId) * entry.Cycle.DamagePerTick / 100))
                : entry.Cycle.DamagePerTick;
            hits.Add((entry.TargetId, entry.SkillId, dmg));
            int rem = entry.RemainingTicks - 1;
            if (rem <= 0) PeriodicDamage.RemoveAt(i);
            else PeriodicDamage[i] = entry with { NextTickAt = entry.NextTickAt + entry.Cycle.IntervalSeconds, RemainingTicks = rem };
        }
        return hits;
    }

    public void StepSoldiers(double now)
    {
        foreach (int actor in Soldiers.Keys.ToArray())
        {
            if (now >= Soldiers[actor].Expires) Soldiers.Remove(actor);
        }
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
