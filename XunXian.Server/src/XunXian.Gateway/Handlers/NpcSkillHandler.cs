using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Persistence;

namespace XunXian.Gateway.Handlers;

public sealed partial class CombatPacketHandler
{
    private sealed record NpcCast(TimedSkillCast Clock, GatewayPeerSession Target, ushort Yaw, int ObjectId);
    private readonly Dictionary<GatewayNpcEntity, NpcCast> npcCasts = [];

    private void BeginNpcCast(GatewayNpcEntity npc, GatewayPeerSession target, int skillId, double now, double sight,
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

        ushort yaw = (ushort)SkillMotionMath.WorldHeading(npc.Position, target.Position);
        npcCasts[npc] = new(new TimedSkillCast(program, now), target, yaw, npc.ObjectId);
        npc.Actor.CooldownReadyAt[skillId] = now + Math.Max(program.Duration, program.Cooldown);
        var packet = GatewayWorldEntry.EncodeSkillStart((ushort)npc.ObjectId, (ushort)skillId, (ushort)target.AutoId, 0,
            (uint)NextDraw(int.MaxValue), yaw, npc.Position.X, npc.Position.Z, npc.NavId);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, 0, packet));
        if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} NPC CAST actor={npc.ObjectId} skill={skillId} duration={program.Duration:F2}");
    }

    private void AdvanceNpcCast(GatewayNpcEntity npc, NpcCast cast, double now, double sight,
        IReadOnlyCollection<GatewayPeerSession> peers, List<OutboundDelivery> deliveries)
    {
        var target = cast.Target;
        if (npc.ObjectId != cast.ObjectId || !target.InWorld || target.SceneId != npc.SceneId || target.CombatHealth <= 0 ||
            cast.Clock.Advance(now, effect => ApplyNpcEffect(npc, cast, effect, sight, peers, deliveries)))
            npcCasts.Remove(npc);
    }

    private bool ApplyNpcEffect(GatewayNpcEntity npc, NpcCast cast, CastEffect effect, double sight,
        IReadOnlyCollection<GatewayPeerSession> peers, List<OutboundDelivery> deliveries)
    {
        if (effect is not CastContact { TravelPerStep: 0 } hit) return true;
        var target = cast.Target;
        var save = ReadPlayerSave(target);
        if (save == null) return false;
        int damage;
        try
        {
            if (Vec3F.DistanceXZ(npc.Position, target.Position) > hit.Reach + onlineSkills!.ActorRadius(target.Appearance.Model) ||
                !SkillMotionMath.InArc(npc.Position, target.Position, cast.Yaw, hit.Arc)) return true;
            damage = Math.Min(target.CombatHealth, onlineSkills.NpcPhysicalDamage(npc.Actor.Profile.BaseAttack, npc.Level, hit, save));
        }
        catch (Exception error) when (error is InvalidDataException or InvalidOperationException or KeyNotFoundException or FormatException or OverflowException)
        {
            if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} NPC CAST interrupted actor={npc.ObjectId} reason={error.Message}");
            return false;
        }
        if (damage <= 0) return true;

        target.CombatHealth -= damage;
        target.LastCombatMs = Environment.TickCount64;
        var updated = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [PlayerAttributeIds.Health] = target.CombatHealth });
        if (target.CombatHealth == 0)
        {
            target.DeadAreaId = (ushort)(target.SceneId == 133 ? 243 : 2);
            updated = SaveDelta.Append(updated, SaveWriter.Scalars(new Dictionary<int, object> { [30] = target.DeadAreaId }));
            npc.Actor.ThreatTargets.Remove(target.AutoId);
            deliveries.Add(new(target, 0, GatewayWorldEntry.EncodeCharacterDeath((ushort)target.AutoId)));
        }
        WritePlayerSave(target, updated);
        deliveries.Add(new(target, 0, GatewayWorldEntry.EncodePlayerAttribute(PlayerAttributeIds.Health, target.CombatHealth)));
        var hitPacket = GatewayWorldEntry.EncodeCombatValue((ushort)target.AutoId, (uint)damage, 3);
        foreach (var viewer in NpcViewers(npc, peers, sight)) deliveries.Add(new(viewer, 0, hitPacket));
        if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} NPC HIT actor={npc.ObjectId} target={target.AutoId} damage={damage} health={target.CombatHealth}");
        return true;
    }

    private static IEnumerable<GatewayPeerSession> NpcViewers(GatewayNpcEntity npc, IReadOnlyCollection<GatewayPeerSession> peers,
        double sight) => peers.Where(peer => peer.SceneId == npc.SceneId && peer.VisibleNpcs.Contains(npc.ObjectId) &&
        Vec3F.DistanceXZ(peer.Position, npc.Position) <= sight);
}
