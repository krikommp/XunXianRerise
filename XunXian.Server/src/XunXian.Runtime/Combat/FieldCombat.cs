using XunXian.Core;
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

public sealed record FightTransition(int ActionId, float DurationSeconds, int TargetPhase, bool Interruptible = false, float HealthThresholdRatio = 0.5f);

public sealed record SentryProfile(
    int TemplateId,
    int Level,
    int MaxHealth,
    int BaseAttack,
    float AggroRangeMetres,
    IReadOnlyList<AttackBand> Bands,
    IReadOnlyList<FightRule> Rules,
    IReadOnlyDictionary<int, int> CooldownsSeconds,
    float LeashRangeMetres = 40f,
    SelfHeal? SelfHeal = null,
    IReadOnlyList<FightTransition>? Transitions = null);

public sealed class SentryActor
{
    public int ObjectId { get; }
    public int Generation { get; private set; }
    public SentryProfile Profile { get; }
    public Vec3F SpawnPosition { get; }
    public Vec3F Position { get; set; }
    public int Health { get; set; }
    public int MaxHealth => Profile.MaxHealth;
    public int Phase { get; set; }
    public int? FirstAttackerId { get; set; }
    public int? TauntTargetId { get; set; }
    public double? TauntExpiresAt { get; set; }
    public double? DeadUntil { get; set; }
    public double BusyUntil { get; set; }
    public double NextActionAt { get; set; }
    public bool IsAlive => Health > 0 && !DeadUntil.HasValue;
    public Dictionary<int, long> ThreatTargets { get; } = [];
    public Dictionary<int, double> CooldownReadyAt { get; } = [];
    public Dictionary<int, (ushort Group, double Deadline)> Effects { get; } = [];

    public SentryActor(int objectId, SentryProfile profile, Vec3F spawnPosition, int generation = 1)
    {
        ObjectId = objectId;
        Profile = profile;
        SpawnPosition = spawnPosition;
        Position = spawnPosition;
        Health = profile.MaxHealth;
        Generation = generation;
    }

    public void ResetForRespawn()
    {
        Generation++;
        Position = SpawnPosition;
        Health = Profile.MaxHealth;
        Phase = 0;
        FirstAttackerId = null;
        TauntTargetId = null;
        TauntExpiresAt = null;
        DeadUntil = null;
        BusyUntil = 0;
        NextActionAt = 0;
        ThreatTargets.Clear();
        CooldownReadyAt.Clear();
        Effects.Clear();
    }
}

public sealed record SentryAiStepResult(
    string State,
    int? SelectedTargetId = null,
    int? SelectedSkillId = null,
    int? TransitionedPhase = null);

public sealed record SentryDeathResult(
    int? FirstAttackerId,
    IReadOnlyList<(int TemplateId, int Quantity)> Drops);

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
        Func<int, int> draw) =>
        DropTableRow.Read(manager, dropTableId).Roll(draw);
}

public sealed class FieldCombatEngine
{
    public CombatEffectContext Effects { get; }
    public TableManager Manager { get; }

    public FieldCombatEngine(TableManager manager)
    {
        Manager = manager;
        Effects = new CombatEffectContext(manager);
    }

    public static void OnDamaged(SentryActor sentry, int attackerId, int damage, long threatDelta, bool percentageThreat)
    {
        if (!sentry.IsAlive || damage <= 0) return;
        sentry.FirstAttackerId ??= attackerId;
        sentry.Health = Math.Max(0, sentry.Health - damage);
        CombatRules.ChangeThreat(sentry.ThreatTargets, attackerId, threatDelta, percentageThreat, scenePlayers: true);
    }

    public void ApplyTaunt(SentryActor sentry, int attackerId, double expiresAt)
    {
        if (!sentry.IsAlive) return;
        CombatRules.ChangeThreat(sentry.ThreatTargets, attackerId, 1, percentage: false, scenePlayers: true);
        sentry.TauntTargetId = attackerId;
        sentry.TauntExpiresAt = expiresAt;
    }

    public SentryAiStepResult StepAi(
        SentryActor sentry,
        Func<int, Vec3F?> getTargetPos,
        double now,
        Func<int, int> draw)
    {
        if (!sentry.IsAlive) return new SentryAiStepResult("dead");
        if (now < sentry.BusyUntil || now < sentry.NextActionAt) return new SentryAiStepResult("busy");

        if (Vec3F.DistanceXZ(sentry.Position, sentry.SpawnPosition) > sentry.Profile.LeashRangeMetres)
        {
            sentry.ResetForRespawn();
            return new SentryAiStepResult("leashed");
        }

        if (sentry.ThreatTargets.Count == 0)
            return new SentryAiStepResult("idle");

        if (sentry.Effects.Count > 0 && CombatEffectMath.BlocksCast(Effects,
            sentry.Effects.GroupBy(entry => (int)entry.Value.Group)
                .ToDictionary(group => group.Key, group =>
                {
                    var longest = group.MaxBy(entry => entry.Value.Deadline);
                    return (Serial: longest.Key, Deadline: longest.Value.Deadline);
                }), now))
            return new SentryAiStepResult("controlled");

        // Phase transition check (e.g., Boss HP thresholds)
        int? newPhase = null;
        if (sentry.Profile.Transitions != null)
        {
            foreach (var tr in sentry.Profile.Transitions)
            {
                if (tr.TargetPhase > sentry.Phase && sentry.Health <= (int)(sentry.MaxHealth * tr.HealthThresholdRatio))
                {
                    sentry.Phase = tr.TargetPhase;
                    newPhase = tr.TargetPhase;
                    break;
                }
            }
        }

        // Self-heal check
        if (sentry.Profile.SelfHeal != null)
        {
            float hpRatio = (float)sentry.Health / Math.Max(1, sentry.MaxHealth);
            foreach (var slot in sentry.Profile.SelfHeal.Slots)
            {
                if (hpRatio <= slot.ThresholdRatio && IsReady(sentry, slot.SkillId, now))
                {
                    sentry.CooldownReadyAt[slot.SkillId] = now + slot.CooldownSeconds;
                    return new SentryAiStepResult("self_heal", sentry.ObjectId, slot.SkillId, newPhase);
                }
            }
        }

        var (targetId, _) = CombatRules.SelectThreat(sentry.ThreatTargets, sentry.TauntTargetId ?? -1, sentry.TauntExpiresAt, now);
        var targetPos = getTargetPos(targetId);
        if (!targetPos.HasValue)
        {
            sentry.ThreatTargets.Remove(targetId);
            return new SentryAiStepResult("target_lost");
        }

        float dist = Vec3F.DistanceXZ(sentry.Position, targetPos.Value);
        int? chosenSkill = SelectSkillForRange(sentry, dist, now, draw);
        if (chosenSkill.HasValue)
        {
            int cd = sentry.Profile.CooldownsSeconds.GetValueOrDefault(chosenSkill.Value, 1);
            sentry.CooldownReadyAt[chosenSkill.Value] = now + cd;
            return new SentryAiStepResult("cast", targetId, chosenSkill.Value, newPhase);
        }

        return new SentryAiStepResult("pursue", targetId, null, newPhase);
    }

    public SentryDeathResult OnDeath(SentryActor sentry, double now, double respawnSeconds, Func<int, int> draw, int? dropTableId = null)
    {
        sentry.Health = 0;
        sentry.DeadUntil = now + respawnSeconds;
        int? owner = sentry.FirstAttackerId;
        sentry.ThreatTargets.Clear();
        var drops = dropTableId.HasValue
            ? FieldCombatMath.RollDropTable(Manager, dropTableId.Value, draw)
            : [];
        return new SentryDeathResult(owner, drops);
    }

    public bool TryRespawn(SentryActor sentry, double now)
    {
        if (!sentry.DeadUntil.HasValue || now < sentry.DeadUntil.Value) return false;
        sentry.ResetForRespawn();
        return true;
    }

    private static bool IsReady(SentryActor sentry, int skillId, double now) =>
        !sentry.CooldownReadyAt.TryGetValue(skillId, out double readyAt) || now >= readyAt;

    private static int? SelectSkillForRange(SentryActor sentry, float distance, double now, Func<int, int> draw)
    {
        foreach (var rule in sentry.Profile.Rules)
        {
            foreach (var opt in rule.Options)
            {
                if (distance >= opt.Range.MinMetres && distance <= opt.Range.MaxMetres && IsReady(sentry, opt.SkillId, now))
                    return opt.SkillId;
            }
        }

        var inReach = new List<int>();
        foreach (var band in sentry.Profile.Bands)
        {
            if (distance < band.MinRange || distance > band.MaxRange) continue;
            foreach (int sid in band.SkillIds)
            {
                if (IsReady(sentry, sid, now)) inReach.Add(sid);
            }
        }
        if (inReach.Count == 0) return null;
        return inReach[draw(inReach.Count)];
    }
}
