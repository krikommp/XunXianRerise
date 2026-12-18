using XunXian.Core;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Persistence;
using XunXian.Protocol;

namespace XunXian.Runtime.Scenes;

public sealed partial class OnlineCombat
{
    private sealed record NpcCast(TimedSkillCast Clock, OnlinePlayer Target, ushort Yaw, int ObjectId, double End, SkillSelection Selection)
    {
        public int TargetId { get; } = Target.AutoId;
    }
    private sealed record NpcProjectile(OnlinePlayer Target, CastContact Hit, ushort Yaw, int ObjectId, double Due, SkillSelection Selection)
    {
        public int TargetId { get; } = Target.AutoId;
    }
    private readonly Dictionary<OnlineNpc, NpcCast> npcCasts = [];
    private readonly List<(OnlineNpc Npc, NpcProjectile Projectile)> npcProjectiles = [];

    private void EndNpcCast(OnlineNpc npc)
    {
        if (npcCasts.Remove(npc, out var cast)) cast.Selection.Dispose();
    }

    private void EndNpcProjectiles(OnlineNpc npc)
    {
        foreach (var launched in npcProjectiles.Where(item => item.Npc == npc).ToArray())
        {
            npcProjectiles.Remove(launched);
            launched.Projectile.Selection.Dispose();
        }
    }

    internal void ClearNpcAbilities()
    {
        foreach (var npc in npcCasts.Keys.ToArray()) EndNpcCast(npc);
        foreach (var (npc, _) in npcProjectiles.ToArray()) EndNpcProjectiles(npc);
    }

    private bool BeginNpcCast(OnlineNpc npc, OnlinePlayer target, int skillId, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        using var selected = SelectSkills();
        if (selected == null) return false;
        var rules = selected.Rules;
        CastProgram program;
        try
        {
            var groups = npc.Actor.Effects.Values.Where(entry => entry.Deadline > now)
                .Select(entry => (int)entry.Group).ToHashSet();
            program = rules.Compile(skillId, 1, groups, false, NextDraw, npc: true);
            if (!program.RequiresTarget || Vec3F.DistanceXZ(npc.Position, target.Position) >
                program.Reach + rules.ActorRadius(target.Appearance.Model) + rules.ActorRadius(npc.TemplateId)) return false;
        }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            return false;
        }

        double duration = Math.Max(program.Duration, npc.Actor.Profile.CooldownsSeconds.GetValueOrDefault(skillId, 1));
        ushort yaw = (ushort)SkillMotionMath.WorldHeading(npc.Position, target.Position);
        npc.Actor.BusyUntil = now + duration;
        npc.Actor.NextActionAt = now + duration;
        npcCasts[npc] = new(new TimedSkillCast(program, now), target, yaw, npc.ObjectId, now + duration, selected.Retain());
        var packet = new SkillStart((ushort)npc.ObjectId, (ushort)skillId, (ushort)target.AutoId, 0,
            (uint)NextDraw(int.MaxValue), yaw, npc.Position.X, npc.Position.Z, npc.NavId);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, packet));
        return true;
    }

    private void AdvanceNpcCast(OnlineNpc npc, NpcCast cast, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        var target = cast.Target;
        if (npc.ObjectId != cast.ObjectId || target.AutoId != cast.TargetId || !target.InWorld || target.SceneId != npc.SceneId || target.GzsIndex != npc.Line || target.CombatHealth <= 0)
        {
            EndNpcCast(npc);
            return;
        }
        bool done = cast.Clock.Advance(now, effect => ApplyNpcEffect(npc, cast, effect, now, sight, peers, deliveries));
        if (done && now >= cast.End) EndNpcCast(npc);
    }

    private bool ApplyNpcEffect(OnlineNpc npc, NpcCast cast, CastEffect effect, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        var target = cast.Target;
        switch (effect)
        {
            case CastState state:
            {
                ushort serial = Enumerable.Range(1, 100).Select(i => (ushort)i).FirstOrDefault(i => !npc.Actor.Effects.ContainsKey(i));
                if (serial == 0) return false;
                npc.Actor.Effects[serial] = (state.Group, now + state.Duration);
                foreach (var viewer in NpcViewers(npc, peers, sight))
                    deliveries.Add(new(viewer, new SwordState((ushort)npc.ObjectId, state.Group,
                        serial, Remove: false, Duration: state.Duration)));
                return true;
            }
            case CastContact hit:
                if (hit.TravelPerStep > 0)
                {
                    int flightSteps = Math.Max(1, (int)Math.Truncate(Vec3F.DistanceXZ(npc.Position, target.Position) / hit.TravelPerStep));
                    npcProjectiles.Add((npc, new(target, hit, cast.Yaw, cast.ObjectId,
                        now + flightSteps * (WorldClock.StepMs / 1000d), cast.Selection.Retain())));
                    return true;
                }
                ResolveNpcHit(npc, target, hit, cast.Yaw, sight, peers, now, deliveries, cast.Selection.Rules);
                return true;
            default:
                return true;
        }
    }

    private void PollNpcProjectiles(double now, double sight, IReadOnlyCollection<OnlinePlayer> peers,
        List<WorldDelivery> deliveries)
    {
        foreach (var (npc, projectile) in npcProjectiles.Where(item => item.Projectile.Due <= now).ToArray())
        {
            npcProjectiles.Remove((npc, projectile));
            using var selection = projectile.Selection;
            if (npc.ObjectId != projectile.ObjectId || projectile.Target.AutoId != projectile.TargetId || !npc.Actor.IsAlive || !projectile.Target.InWorld ||
                projectile.Target.SceneId != npc.SceneId || projectile.Target.GzsIndex != npc.Line || projectile.Target.CombatHealth <= 0) continue;
            ResolveNpcHit(npc, projectile.Target, projectile.Hit, projectile.Yaw, sight, peers, now, deliveries, selection.Rules, checkRange: false);
        }
    }

    private static void ExpireNpcEffects(OnlineNpc npc, double now, double sight,
        IReadOnlyCollection<OnlinePlayer> peers, List<WorldDelivery> deliveries)
    {
        if (npc.Actor.Effects.Count == 0) return;
        OnlinePlayer[]? viewers = null;
        foreach (var (serial, entry) in npc.Actor.Effects.ToArray())
        {
            if (now >= entry.Deadline)
            {
                npc.Actor.Effects.Remove(serial);
                viewers ??= NpcViewers(npc, peers, sight).ToArray();
                var packet = new SwordState((ushort)npc.ObjectId, entry.Group, (ushort)serial, Remove: true);
                foreach (var viewer in viewers) deliveries.Add(new(viewer, packet));
            }
        }
    }

    private void ResolveNpcHit(OnlineNpc npc, OnlinePlayer target, CastContact hit, ushort yaw,
        double sight, IReadOnlyCollection<OnlinePlayer> peers, double now, List<WorldDelivery> deliveries, IOnlineSkillRules rules,
        bool checkRange = true)
    {
        if (checkRange && (Vec3F.DistanceXZ(npc.Position, target.Position) > hit.Reach + rules.ActorRadius(target.Appearance.Model) ||
            !SkillMotionMath.InArc(npc.Position, target.Position, yaw, hit.Arc))) return;
        var snapshot = ReadPlayerState(target);
        if (snapshot == null) return;
        var save = controlPlane.Materialize(snapshot);
        int damage;
        try { damage = Math.Min(target.CombatHealth, rules.NpcPhysicalDamage(npc.Actor.Profile.BaseAttack, npc.Level, hit, save)); }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            return;
        }
        if (damage <= 0) return;
        target.TakeDamage(damage, checked((ushort)npc.Spawn.Source.Area), save, blob => WritePlayerSave(snapshot, blob));
        target.LastCombatMs = (long)(now * 1000);
        AddSummonThreat(target, npc);
        if (target.CombatHealth == 0)
        {
            World.ClearSummons(target);
            npc.Actor.ThreatTargets.Remove(target.AutoId);
            foreach (var observer in Viewers(target, peers, sight))
                deliveries.Add(new(observer, new CharacterDeath((ushort)target.AutoId)));
        }
        deliveries.Add(new(target, new PlayerAttribute(PlayerAttributeIds.Health, target.CombatHealth)));
        var packet = new CombatValue((ushort)target.AutoId, (uint)damage, 3);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, packet));
    }

    private static IEnumerable<OnlinePlayer> NpcViewers(OnlineNpc npc, IReadOnlyCollection<OnlinePlayer> peers,
        double sight) => peers.Where(peer => peer.SceneId == npc.SceneId && peer.GzsIndex == npc.Line && peer.VisibleNpcs.Contains(npc.ObjectId) &&
        Vec3F.DistanceXZ(peer.Position, npc.Position) <= sight);
}
