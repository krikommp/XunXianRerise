using XunXian.Core;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Protocol;

namespace XunXian.Runtime.Scenes;

public sealed record NpcMotionRule(int Template, float MetresPerSecond, float AggroRadius, float LeashRadius);
public sealed record SummonRule(ushort Skill, int Template, int Appearance, string Name, int Limit,
    float LifetimeSeconds, int HealthPercent, int AttackPercent, float MetresPerSecond, float Reach,
    float AttackInterval, float FollowDistance, float TeleportDistance);

public sealed partial class OnlineCombat
{
    private IReadOnlyDictionary<int, NpcMotionRule> npcMotion = new Dictionary<int, NpcMotionRule>();
    private IReadOnlyDictionary<ushort, SummonRule> summons = new Dictionary<ushort, SummonRule>();

    public void ConfigureNpcMotion(IEnumerable<NpcMotionRule> rules)
    {
        var candidates = rules.ToDictionary(rule => rule.Template);
        if (candidates.Values.Any(rule => rule.Template <= 0 || !Positive(rule.MetresPerSecond) ||
            !float.IsFinite(rule.AggroRadius) || rule.AggroRadius < 0 || !Positive(rule.LeashRadius)))
            throw new InvalidDataException("invalid NPC movement configuration");
        npcMotion = candidates;
    }

    public void ConfigureSummons(IEnumerable<SummonRule> rules)
    {
        var candidates = rules.ToDictionary(rule => rule.Skill);
        if (candidates.Values.Any(rule => rule.Skill == 0 || rule.Template is <= 0 or > ushort.MaxValue ||
            rule.Appearance <= 0 || string.IsNullOrWhiteSpace(rule.Name) || rule.Limit <= 0 ||
            rule.HealthPercent <= 0 || rule.AttackPercent < 0 || !Positive(rule.LifetimeSeconds) || !Positive(rule.MetresPerSecond) ||
            !Positive(rule.Reach) || !Positive(rule.AttackInterval) || !Positive(rule.FollowDistance) ||
            !Positive(rule.TeleportDistance) || rule.TeleportDistance <= rule.FollowDistance))
            throw new InvalidDataException("invalid summon configuration");
        summons = candidates;
    }

    private static bool Positive(float value) => float.IsFinite(value) && value > 0;

    private bool StepNpcBeforeAttack(OnlineNpc npc, NpcMotionRule motion, IReadOnlyCollection<OnlinePlayer> peers,
        double sight, List<WorldDelivery> deliveries)
    {
        var actor = npc.Actor;
        if (Vec3F.DistanceXZ(actor.Position, actor.SpawnPosition) > motion.LeashRadius)
            npc.Returning = true;
        var nearby = peers.Where(player => player.CombatHealth > 0 && player.SceneId == npc.SceneId && player.GzsIndex == npc.Line &&
            Vec3F.DistanceXZ(player.Position, actor.SpawnPosition) <= motion.LeashRadius).ToArray();
        foreach (int target in actor.ThreatTargets.Keys.ToArray())
            if (!nearby.Any(player => player.AutoId == target)) actor.ThreatTargets.Remove(target);

        if (npc.Returning || (actor.ThreatTargets.Count == 0 && Vec3F.DistanceXZ(actor.Position, actor.SpawnPosition) > .01f))
        {
            npc.Returning = true;
            actor.ThreatTargets.Clear();
            MoveActor(npc, actor.SpawnPosition, motion.MetresPerSecond, peers, sight, deliveries);
            if (Vec3F.DistanceXZ(actor.Position, actor.SpawnPosition) <= .01f)
            {
                actor.Health = actor.MaxHealth;
                actor.FirstAttackerId = null;
                actor.TauntTargetId = null;
                actor.Effects.Clear();
                actor.CooldownReadyAt.Clear();
                npc.Returning = false;
                foreach (var viewer in NpcViewers(npc, peers, sight))
                    deliveries.Add(new(viewer, new ActorRatio((ushort)npc.ObjectId, 8, 100)));
            }
            return true;
        }
        if (motion.AggroRadius > 0 && actor.ThreatTargets.Count == 0)
        {
            var target = nearby.OrderBy(player => Vec3F.DistanceXZ(player.Position, npc.Position)).FirstOrDefault();
            if (target != null && Vec3F.DistanceXZ(target.Position, npc.Position) <= motion.AggroRadius)
                actor.ThreatTargets[target.AutoId] = 1;
        }
        return false;
    }

    private void SpawnSummon(OnlinePlayer owner, ushort skill, double now, byte[] save)
    {
        if (!summons.TryGetValue(skill, out var rule)) return;
        int strength = Math.Max(0, PlayerAttributes.Read(save).GetValueOrDefault(PlayerAttributeIds.Strength));
        int attack = checked((int)(strength * (long)rule.AttackPercent / 100));
        World.Summon(owner, rule, now, attack);
    }

    private void AddSummonThreat(OnlinePlayer owner, OnlineNpc target)
    {
        foreach (var summon in World.NpcsInScene(owner.SceneId, owner.GzsIndex)
            .Where(npc => npc.Summoner == owner && npc.Actor.IsAlive && npc != target))
            summon.Actor.ThreatTargets[target.ObjectId] = Math.Max(1, summon.Actor.ThreatTargets.GetValueOrDefault(target.ObjectId));
    }

    internal bool ForceSummonTarget(OnlinePlayer owner, ushort summonId, ushort targetId, double sight)
    {
        var summon = World.FindNpc(owner.SceneId, owner.GzsIndex, summonId);
        var target = FindVisibleNpc(owner, targetId, sight);
        if (summon is not { Actor.IsAlive: true } || summon.Summoner != owner || target == null ||
            !target.Attackable || target.Summoner == owner) return false;
        AddSummonThreat(owner, target);
        summon.ForcedTarget = target.ObjectId;
        return true;
    }

    private void StepSummon(OnlineNpc npc, OnlinePlayer owner, IReadOnlyCollection<OnlinePlayer> peers,
        double now, double sight, List<WorldDelivery> deliveries)
    {
        if (!owner.InWorld || owner.SceneId != npc.SceneId || owner.GzsIndex != npc.Line ||
            owner.CombatHealth <= 0 || now >= npc.ExpiresAt || !npc.Actor.IsAlive)
        {
            World.RemoveSummon(npc);
            return;
        }
        var rule = npc.Summon!;
        var target = World.NpcsInScene(npc.SceneId, npc.Line).Where(other => other != npc && other.Actor.IsAlive &&
                other.Summoner != owner && npc.Actor.ThreatTargets.ContainsKey(other.ObjectId))
            .OrderByDescending(other => other.ObjectId == npc.ForcedTarget)
            .ThenByDescending(other => npc.Actor.ThreatTargets[other.ObjectId]).FirstOrDefault();
        if (target != null)
        {
            if (Vec3F.DistanceXZ(npc.Position, target.Position) > rule.Reach)
                MoveActor(npc, target.Position, rule.MetresPerSecond, peers, sight, deliveries);
            else if (now >= npc.Actor.NextActionAt && npc.Actor.Profile.BaseAttack > 0)
            {
                npc.Actor.NextActionAt = now + rule.AttackInterval;
                ApplyOnlineHit(owner, new(null, target), npc.Actor.Profile.BaseAttack, peers, sight, now, deliveries, fromSummon: true);
            }
            return;
        }
        float distance = Vec3F.DistanceXZ(npc.Position, owner.Position);
        if (distance > rule.TeleportDistance && owner.Navigation?.ResolveEntry(
            new RefreshMarker("summon follow", owner.Position.X, owner.Position.Y, owner.Position.Z, "0")) is { } point)
        {
            npc.Actor.Position = WorldMaps.Position(point);
            npc.NavId = point.NavigationId;
            PublishActorMovement(npc, peers, sight, deliveries);
        }
        else if (distance > rule.FollowDistance)
            MoveActor(npc, owner.Position, rule.MetresPerSecond, peers, sight, deliveries);
    }

    private void MoveActor(OnlineNpc npc, Vec3F point, float metresPerSecond, IReadOnlyCollection<OnlinePlayer> peers,
        double sight, List<WorldDelivery> deliveries)
    {
        if (World.MoveNpc(npc, point, metresPerSecond * WorldClock.StepMs / 1000))
            PublishActorMovement(npc, peers, sight, deliveries);
    }

    private static void PublishActorMovement(OnlineNpc npc, IReadOnlyCollection<OnlinePlayer> peers, double sight,
        List<WorldDelivery> deliveries)
    {
        var packet = new GroundMovement((ushort)npc.ObjectId, 8, npc.Position, npc.NavId, 0);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, packet));
    }
}
