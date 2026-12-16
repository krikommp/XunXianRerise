using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Persistence;

namespace XunXian.Gateway.Handlers;

public sealed partial class CombatPacketHandler
{
    private sealed record NpcCast(TimedSkillCast Clock, GatewayPeerSession Target, ushort Yaw, int ObjectId, double End);
    private sealed record NpcProjectile(GatewayPeerSession Target, CastContact Hit, ushort Yaw, int ObjectId, double Due);
    private readonly Dictionary<OnlineNpc, NpcCast> npcCasts = [];
    private readonly List<(OnlineNpc Npc, NpcProjectile Projectile)> npcProjectiles = [];

    private void BeginNpcCast(OnlineNpc npc, GatewayPeerSession target, int skillId, double now, double sight,
        IReadOnlyCollection<GatewayPeerSession> peers, List<OutboundDelivery> deliveries)
    {
        CastProgram program;
        try
        {
            program = onlineSkills!.Compile(skillId, 1, npc.Actor.Effects.Keys.ToHashSet(), false, NextDraw, npc: true);
            if (!program.RequiresTarget || Vec3F.DistanceXZ(npc.Position, target.Position) >
                program.Reach + onlineSkills.ActorRadius(target.Appearance.Model) + onlineSkills.ActorRadius(npc.TemplateId)) return;
        }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} NPC CAST rejected actor={npc.ObjectId} skill={skillId} reason={error.Message}");
            return;
        }

        double duration = Math.Max(program.Duration, npc.Actor.Profile.CooldownsSeconds.GetValueOrDefault(skillId, 1));
        ushort yaw = (ushort)SkillMotionMath.WorldHeading(npc.Position, target.Position);
        npc.Actor.BusyUntil = now + duration;
        npc.Actor.NextActionAt = now + duration;
        npcCasts[npc] = new(new TimedSkillCast(program, now), target, yaw, npc.ObjectId, now + duration);
        var packet = GatewayWorldEntry.EncodeSkillStart((ushort)npc.ObjectId, (ushort)skillId, (ushort)target.AutoId, 0,
            (uint)NextDraw(int.MaxValue), yaw, npc.Position.X, npc.Position.Z, npc.NavId);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, 0, packet));
        if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} NPC CAST actor={npc.ObjectId} skill={skillId} duration={duration:F2}");
    }

    private void AdvanceNpcCast(OnlineNpc npc, NpcCast cast, double now, double sight,
        IReadOnlyCollection<GatewayPeerSession> peers, List<OutboundDelivery> deliveries)
    {
        var target = cast.Target;
        if (npc.ObjectId != cast.ObjectId || !target.InWorld || target.SceneId != npc.SceneId || target.GzsIndex != npc.Line || target.CombatHealth <= 0)
        {
            npcCasts.Remove(npc);
            return;
        }
        bool done = cast.Clock.Advance(now, effect => ApplyNpcEffect(npc, cast, effect, now, sight, peers, deliveries));
        if (done && now >= cast.End) npcCasts.Remove(npc);
    }

    private bool ApplyNpcEffect(OnlineNpc npc, NpcCast cast, CastEffect effect, double now, double sight,
        IReadOnlyCollection<GatewayPeerSession> peers, List<OutboundDelivery> deliveries)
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
                    deliveries.Add(new(viewer, 0, GatewayWorldEntry.EncodeSwordState((ushort)npc.ObjectId, state.Group,
                        serial, remove: false, duration: state.Duration)));
                return true;
            }
            case CastContact hit:
                if (hit.TravelPerStep > 0)
                {
                    int flightSteps = Math.Max(1, (int)Math.Truncate(Vec3F.DistanceXZ(npc.Position, target.Position) / hit.TravelPerStep));
                    npcProjectiles.Add((npc, new(target, hit, cast.Yaw, cast.ObjectId, now + flightSteps * (WorldClock.StepMs / 1000d))));
                    return true;
                }
                ResolveNpcHit(npc, target, hit, cast.Yaw, sight, peers, now, deliveries);
                return true;
            default:
                return true;
        }
    }

    private void PollNpcProjectiles(double now, double sight, IReadOnlyCollection<GatewayPeerSession> peers,
        List<OutboundDelivery> deliveries)
    {
        foreach (var (npc, projectile) in npcProjectiles.Where(item => item.Projectile.Due <= now).ToArray())
        {
            npcProjectiles.Remove((npc, projectile));
            if (npc.ObjectId != projectile.ObjectId || !npc.Actor.IsAlive || !projectile.Target.InWorld ||
                projectile.Target.SceneId != npc.SceneId || projectile.Target.GzsIndex != npc.Line || projectile.Target.CombatHealth <= 0) continue;
            ResolveNpcHit(npc, projectile.Target, projectile.Hit, projectile.Yaw, sight, peers, now, deliveries);
        }
    }

    private void ResolveNpcHit(OnlineNpc npc, GatewayPeerSession target, CastContact hit, ushort yaw,
        double sight, IReadOnlyCollection<GatewayPeerSession> peers, double now, List<OutboundDelivery> deliveries)
    {
        if (Vec3F.DistanceXZ(npc.Position, target.Position) > hit.Reach + onlineSkills!.ActorRadius(target.Appearance.Model) ||
            !SkillMotionMath.InArc(npc.Position, target.Position, yaw, hit.Arc)) return;
        var save = ReadPlayerSave(target);
        if (save == null) return;
        int damage;
        try { damage = Math.Min(target.CombatHealth, onlineSkills.NpcPhysicalDamage(npc.Actor.Profile.BaseAttack, npc.Level, hit, save)); }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} NPC CAST interrupted actor={npc.ObjectId} reason={error.Message}");
            return;
        }
        if (damage <= 0) return;
        target.CombatHealth -= damage;
        target.LastCombatMs = Environment.TickCount64;
        var updated = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [PlayerAttributeIds.Health] = target.CombatHealth });
        if (target.CombatHealth == 0)
        {
            target.DeadAreaId = checked((ushort)(npc.Spawn?.Source.Area ?? 0));
            updated = SaveDelta.Append(updated, SaveWriter.Scalars(new Dictionary<int, object> { [30] = target.DeadAreaId }));
            npc.Actor.ThreatTargets.Remove(target.AutoId);
            deliveries.Add(new(target, 0, GatewayWorldEntry.EncodeCharacterDeath((ushort)target.AutoId)));
        }
        WritePlayerSave(target, updated);
        deliveries.Add(new(target, 0, GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Health, target.CombatHealth)));
        var packet = GatewayWorldEntry.EncodeCombatValue((ushort)target.AutoId, (uint)damage, 3);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, 0, packet));
        if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} NPC HIT actor={npc.ObjectId} target={target.AutoId} damage={damage} health={target.CombatHealth}");
    }

    private static IEnumerable<GatewayPeerSession> NpcViewers(OnlineNpc npc, IReadOnlyCollection<GatewayPeerSession> peers,
        double sight) => peers.Where(peer => peer.SceneId == npc.SceneId && peer.GzsIndex == npc.Line && peer.VisibleNpcs.Contains(npc.ObjectId) &&
        Vec3F.DistanceXZ(peer.Position, npc.Position) <= sight);
}
