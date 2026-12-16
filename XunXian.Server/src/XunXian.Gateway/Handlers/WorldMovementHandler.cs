using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Sight;
using XunXian.Gateway.Transport;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Handlers;

public sealed class WorldMovementHandler
{
    private readonly GatewaySightSync sightSync;
    private readonly CombatPacketHandler combat;

    public WorldMovementHandler(GatewaySightSync sightSync, CombatPacketHandler combat)
    {
        this.sightSync = sightSync;
        this.combat = combat;
    }

    public IReadOnlyList<OutboundDelivery> HandleMove(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        var deliveries = new List<OutboundDelivery>();
        var task = NativeAppCodecs.DecodeWorldTask(body);
        if (!session.InWorld || session.CombatHealth <= 0) return [];
        var previous = session.Position;
        if (task.Task == 0 && session.Walk != null)
        {
            session.StopWalk();
            BroadcastStop(session, allPeers, deliveries);
            return deliveries;
        }
        if (task.Task == 0 && session.SkillApproach != null)
        {
            session.SkillApproach = null;
            deliveries.Add(new(session, 0, GatewayWorldEntry.EncodeGroundMove((ushort)session.AutoId,
                8, session.Position, session.AreaId, .21f)));
        }
        if (task.Task == 4)
        {
            if (session.SkillApproach is { } activeApproach)
            {
                var expected = activeApproach.Motion.Advance(Environment.TickCount64 / 1000.0, session.AutoId);
                if (expected is { } routePoint &&
                    Vec3F.DistanceXZ(new Vec3F(task.X, 0, task.Z), routePoint) <= 1.5f)
                {
                    session.MoveTo(routePoint, session.AreaId);
                    SyncSightForMove(session, allPeers, sightRadius, deliveries);
                    return deliveries;
                }
            }
            if (session.SkillApproach is { } approach &&
                Vec3F.DistanceXZ(new Vec3F(task.X, 0, task.Z), approach.Motion.Destination) <= .001f)
                return deliveries;

            var position = new Vec3F(task.X, task.Y, task.Z);
            ulong area = task.AreaId;
            if (!float.IsFinite(task.X) || !float.IsFinite(task.Y) || !float.IsFinite(task.Z)) return [];
            if (session.Navigation is { } navigation)
            {
                if (combat.Rules == null) return [];
                float speed = combat.Rules.GroundSpeed(session.Appearance.Model, session.InFight ? 38 : session.MoveMethod == 1 ? 23 : 22);
                if (!session.BeginWalk(position, speed, Environment.TickCount64 / 1000d)) return [];
            }
            bool interruptedApproach = session.SkillApproach != null;
            session.SkillApproach = null;
            bool movedHorizontally = session.Position.X != position.X || session.Position.Z != position.Z;
            if (movedHorizontally)
            {
                if (session.OnlineCast is { } cast && OnlineSkillRules.IsMeleeBasic(cast.Skill))
                {
                    session.OnlineCast = null;
                    session.SkillProjectiles.Clear();
                    var stop = GatewayWorldEntry.EncodeSkillStop((ushort)session.AutoId, session.Yaw, cast.Seed);
                    foreach (var viewer in allPeers.Where(viewer => viewer.InWorld && viewer.SharesScene(session) &&
                        Vec3F.DistanceXZ(viewer.Position, session.Position) <= sightRadius))
                        deliveries.Add(new(viewer, 0, stop));
                }
            }
            if (session.Walk is {} motion)
            {
                var id = (ushort)session.AutoId;
                var facingPacket = GatewayWorldEntry.EncodeFacing(id, session.Yaw);
                var route = GatewayWorldEntry.EncodeGroundMove(id, 1, motion.Destination, session.DestinationArea, motion.Speed);
                foreach (var viewer in allPeers.Where(p => p.InWorld && p.SharesScene(session) &&
                    (p == session ? !task.Predicted : sightSync.Sees(p.CharacterId, id))))
                {
                    if (viewer != session) deliveries.Add(new(viewer, 0, facingPacket));
                    deliveries.Add(new(viewer, 0, route));
                }
                return deliveries;
            }
            if (interruptedApproach)
            {
                // The destination belongs to the player's new input. Acknowledge it without a facing packet.
                deliveries.Add(new(session, 0, GatewayWorldEntry.EncodeGroundMove((ushort)session.AutoId,
                    8, position, area == 0 ? session.AreaId : area, .21f)));
            }
            session.MoveTo(position, area);
        }
        if (session.Position != previous)
        {
            var actor = (ushort)session.AutoId;
            var facing = GatewayWorldEntry.EncodeFacing(actor, session.Yaw);
            var move = GatewayWorldEntry.EncodeGroundMove(actor, 8, session.Position, session.AreaId, 0);
            foreach (var viewer in allPeers.Where(v => v.InWorld && v.SharesScene(session) &&
                sightSync.Sees(v.CharacterId, actor) && Vec3F.DistanceXZ(v.Position, session.Position) <= sightRadius))
            {
                deliveries.Add(new(viewer, 0, facing));
                deliveries.Add(new(viewer, 0, move));
            }
        }
        SyncSightForMove(session, allPeers, sightRadius, deliveries);
        return deliveries;
    }


    private void BroadcastStop(GatewayPeerSession peer, IReadOnlyCollection<GatewayPeerSession> peers,
        List<OutboundDelivery> deliveries)
    {
        var packet = GatewayWorldEntry.EncodeGroundMove((ushort)peer.AutoId, 8, peer.Position, peer.AreaId, 0);
        foreach (var viewer in peers.Where(p => p.InWorld && p.SharesScene(peer) &&
            (p == peer || sightSync.Sees(p.CharacterId, peer.AutoId)))) deliveries.Add(new(viewer, 0, packet));
    }

    public void Advance(IReadOnlyCollection<GatewayPeerSession> peers, double now, double sight, List<OutboundDelivery> deliveries)
    {
        foreach (var peer in peers.Where(p => p.InWorld && p.Walk != null))
        {
            if (peer.CombatHealth <= 0) peer.StopWalk();
            else if (!peer.AdvanceWalk(now)) continue;
            SyncSightForMove(peer, peers, sight, deliveries);
            if (peer.Walk == null) BroadcastStop(peer, peers, deliveries);
        }
    }

    public IReadOnlyList<OutboundDelivery> HandleMoveMethod(GatewayPeerSession session, byte method,
        IReadOnlyCollection<GatewayPeerSession> allPeers, double sightRadius)
    {
        if (!session.InWorld || !session.OriginalClient) return [];
        ushort actor = (ushort)session.AutoId;
        byte[] packet = [0x71, 0x84, (byte)actor, (byte)(actor >> 8), method];
        if (method == 6) return [new(session, 0, packet)];
        session.MoveMethod = method;
        return allPeers.Where(peer => peer.InWorld && peer.SharesScene(session) &&
            Vec3F.DistanceXZ(peer.Position, session.Position) <= sightRadius)
            .Select(peer => new OutboundDelivery(peer, 0, packet)).ToArray();
    }

    public void SyncSightForMove(
        GatewayPeerSession observer,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius,
        List<OutboundDelivery> deliveries)
    {
        var onlineInScene = allPeers
            .Where(p => p.InWorld && p.SharesScene(observer) && p.HandshakeState == PeerHandshakeState.Established)
            .ToArray();
        var snapshots = onlineInScene
            .Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position))
            .ToArray();
        var byAutoId = onlineInScene.ToDictionary(p => p.AutoId);

        foreach (var query in GatewaySight.Nearby(snapshots, [], sightRadius))
        {
            if (!byAutoId.TryGetValue(query.Observer.AutoId, out var peer)) continue;
            var diff = sightSync.UpdateObserver(query);
            foreach (int enteredAutoId in diff.EnteredPlayers)
            {
                if (byAutoId.TryGetValue(enteredAutoId, out var enteredPeer))
                {
                    deliveries.Add(new OutboundDelivery(peer, 0, BuildPlayerCreatePacket(enteredPeer)));
                    if (peer.OriginalClient)
                    {
                        deliveries.Add(new OutboundDelivery(peer, 0, GatewayWorldEntry.EncodeCharacterCreateFollowup((ushort)enteredPeer.AutoId)));
                    }
                    if (enteredPeer.Walk is {} motion)
                        deliveries.Add(new(peer, 0, GatewayWorldEntry.EncodeGroundMove((ushort)enteredPeer.AutoId,
                            1, motion.Destination, enteredPeer.DestinationArea, motion.Speed)));
                }
            }
            foreach (int leftAutoId in diff.LeftPlayers)
            {
                deliveries.Add(new OutboundDelivery(peer, 0, GatewayWorldEntry.EncodeCharacterOutOfSight((ushort)leftAutoId)));
            }
        }
    }

    public void RemoveFromSight(
        GatewayPeerSession leaving,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        List<OutboundDelivery> deliveries)
    {
        sightSync.RemoveObserver(leaving.CharacterId);
        foreach (var viewer in allPeers.Where(p => p.InWorld && p != leaving))
            if (sightSync.Forget(viewer.CharacterId, leaving.AutoId))
                deliveries.Add(new(viewer, 0, GatewayWorldEntry.EncodeCharacterOutOfSight((ushort)leaving.AutoId)));
    }

    public static byte[] BuildPlayerCreatePacket(GatewayPeerSession peer) =>
        GatewayWorldEntry.EncodePlayerCreate(
            (ushort)peer.AutoId,
            (ushort)peer.Appearance.Model,
            (byte)peer.Appearance.Level,
            (byte)peer.Appearance.Career,
            (peer.Position.X, peer.Position.Y, peer.Position.Z),
            peer.AreaId == 0 ? 1UL : peer.AreaId,
            peer.CharacterId,
            peer.CharacterName,
            peer.VisibleEquipment,
            peer.MoveMethod, peer.Yaw);
}
