using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Sight;
using XunXian.Gateway.Transport;
using XunXian.Runtime.Combat;

namespace XunXian.Gateway.Handlers;

public sealed class CombatPacketHandler
{
    private readonly SkillCatalog? skills;
    private readonly TrialCombatEngine? combatEngine;
    private readonly Dictionary<(ulong CharacterId, int SkillId), long> cooldownUntilMs = [];

    public CombatPacketHandler(SkillCatalog? skills, TrialCombatEngine? combatEngine = null)
    {
        this.skills = skills;
        this.combatEngine = combatEngine;
    }

    public IReadOnlyList<OutboundDelivery> HandleSkillCast(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        var deliveries = new List<OutboundDelivery>();
        var skillCmd = NativeAppCodecs.DecodeWorldSkillTask(body);
        skills?.TryGetDefinition(196, skillCmd.SkillId, out _);

        int manaCost = 0;
        int damage = 0;
        if (combatEngine != null && combatEngine.Skills.TryGetValue(skillCmd.SkillId, out var trialSkill))
        {
            long nowMs = Environment.TickCount64;
            var cdKey = (session.CharacterId, skillCmd.SkillId);
            if (cooldownUntilMs.TryGetValue(cdKey, out long readyAt) && nowMs < readyAt)
            {
                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeFightStatus((ushort)session.AutoId, false)));
                return deliveries;
            }
            if (session.CombatHealth <= 0 || session.CombatMana < trialSkill.ResourceCost)
            {
                deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeFightStatus((ushort)session.AutoId, false)));
                return deliveries;
            }
            manaCost = trialSkill.ResourceCost;
            damage = trialSkill.BaseAmount;
            if (trialSkill.CooldownSeconds > 0)
            {
                cooldownUntilMs[cdKey] = nowMs + (trialSkill.CooldownSeconds * 1000L);
            }
        }

        if (manaCost > 0)
        {
            session.CombatMana -= manaCost;
            deliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodePlayerAttribute(8, session.CombatMana)));
        }

        var castPacket = GatewayWorldEntry.EncodeSkillStart(
            (ushort)session.AutoId,
            skillCmd.SkillId,
            skillCmd.TargetId,
            0,
            skillCmd.ClientTick,
            0,
            skillCmd.AimXyz.X,
            skillCmd.AimXyz.Z,
            skillCmd.AimNavigation);
        deliveries.Add(new OutboundDelivery(session, 0, castPacket));

        var peersInScene = allPeers
            .Where(p => p.InWorld && p.SceneId == session.SceneId && p.HandshakeState == PeerHandshakeState.Established)
            .ToArray();
        var snapshots = peersInScene.Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position)).ToArray();
        var observer = new SightSnapshotPeer(session.CharacterId, session.AutoId, session.Position);
        var query = GatewaySight.Nearby(snapshots, [], sightRadius, observer).First();
        var byAutoId = peersInScene.ToDictionary(p => p.AutoId);

        foreach (int nearbyAutoId in query.NearbyPlayers.Keys)
        {
            if (byAutoId.TryGetValue(nearbyAutoId, out var nearbyPeer))
            {
                deliveries.Add(new OutboundDelivery(nearbyPeer, 0, castPacket));
            }
        }

        if (damage > 0 && skillCmd.TargetId != 0 && byAutoId.TryGetValue(skillCmd.TargetId, out var targetPeer))
        {
            targetPeer.CombatHealth = Math.Max(0, targetPeer.CombatHealth - damage);
            var hpPacket = GatewayWorldEntry.EncodePlayerAttribute(6, targetPeer.CombatHealth);
            var fightPacket = GatewayWorldEntry.EncodeFightStatus((ushort)targetPeer.AutoId, true);
            deliveries.Add(new OutboundDelivery(session, 0, hpPacket));
            deliveries.Add(new OutboundDelivery(targetPeer, 0, hpPacket));
            deliveries.Add(new OutboundDelivery(targetPeer, 0, fightPacket));
        }

        return deliveries;
    }
}
