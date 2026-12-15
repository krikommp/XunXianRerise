using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;

namespace XunXian.Runtime.Combat;

public sealed record NpcAnimation(int ActionId, float DurationSeconds, bool Interruptible = true);

public sealed record AttributeSearch(int AttributeId, int Threshold, bool BelowThreshold);

public sealed record ThreatSearch(float RangeMetres, int MaxTargets, bool OnlyPlayers = true);

public sealed record HealStateChange(int Group, int DurationSeconds, bool RemoveOnHeal);

public sealed record HealSlot(int SkillId, int Weight, int CooldownSeconds, float ThresholdRatio);

public sealed record SelfHeal(IReadOnlyList<HealSlot> Slots, HealStateChange? StateChange = null);

public sealed record SelfAction(int SkillId, int CooldownSeconds, float DurationSeconds);

public sealed record SkillLink(int SourceSkillId, int NextSkillId, int ChancePercent);

public sealed record NpcCastRange(float MinMetres, float MaxMetres);

public sealed record NpcCastStates(IReadOnlySet<int> RequiredStates, IReadOnlySet<int> ForbiddenStates);

public sealed record NpcSummon(int TemplateId, int Count, float RadiusMetres, int LifetimeSeconds);

public sealed record SceneSpawn(int SceneId, int TemplateId, Vec3F Position, int Count);

public sealed record CounterAttack(int TriggerStateGroup, int SkillId, int ChancePercent);

public sealed record AttackBand(float MinRange, float MaxRange, IReadOnlyList<int> SkillIds);

public sealed record RuleOption(int SkillId, int Weight, int CooldownSeconds, NpcCastRange Range);

public sealed record FightRule(int RuleId, IReadOnlyList<RuleOption> Options, AttributeSearch? Condition = null);

public sealed record FriendlyStateHit(int TargetAutoId, int StateGroup, double ExpiresAt);

public sealed record FightTransition(int ActionId, float DurationSeconds, int TargetPhase, bool Interruptible = false);

public sealed record SentryProfile(
    int TemplateId,
    int Level,
    int MaxHealth,
    int BaseAttack,
    float AggroRangeMetres,
    IReadOnlyList<AttackBand> Bands,
    IReadOnlyList<FightRule> Rules,
    IReadOnlyDictionary<int, int> CooldownsSeconds);

public static class FieldCombatMath
{
    public static int NpcSpellPower(int basePower, CombatEffectContext context, IEnumerable<int> activeGroups)
    {
        int flat = CombatEffectMath.Modifier(context, activeGroups, 0, 15);
        int rate = CombatEffectMath.Modifier(context, activeGroups, 1, 15);
        int total = Math.Max(0, basePower + flat);
        return Math.Max(0, total * Math.Max(0, 10000 + rate) / 10000);
    }

    public static (int NextMana, int Drained) DrainMana(int currentMana, int amount, bool isPercent, int maxMana)
    {
        if (currentMana <= 0 || amount <= 0) return (currentMana, 0);
        int loss = isPercent ? Math.Max(1, (int)((long)maxMana * amount / 100)) : amount;
        int drained = Math.Min(currentMana, loss);
        return (currentMana - drained, drained);
    }

    public static (int NextHealth, int Absorbed, int Overflow) PeriodicLoss(
        int currentHealth,
        int rawLoss,
        ShieldBalance? shield)
    {
        if (rawLoss <= 0) return (currentHealth, 0, 0);
        int afterShield = shield != null ? shield.Absorb(rawLoss) : rawLoss;
        int absorbed = rawLoss - afterShield;
        int nextHealth = Math.Max(0, currentHealth - afterShield);
        return (nextHealth, absorbed, afterShield);
    }

    public static IReadOnlyList<(int TemplateId, int Quantity)> RollDropTable(
        TableManager manager,
        int dropTableId,
        Func<int, int> draw)
    {
        var row = manager.Table(118).Row(dropTableId).Cells;
        var results = new List<(int, int)>();
        for (int i = 1; i + 1 < row.Length; i += 2)
        {
            if (string.IsNullOrWhiteSpace(row[i])) continue;
            int item = TableReader.ParseInt(row[i]);
            int chance = TableReader.ParseInt(string.IsNullOrWhiteSpace(row[i + 1]) ? "0" : row[i + 1]);
            if (item > 0 && chance > 0 && draw(10000) < chance)
            {
                results.Add((item, 1));
            }
        }
        return results;
    }
}
