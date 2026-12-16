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
    private readonly SavedScene? scene;

    public WorldMovementHandler(GatewaySightSync sightSync, SavedScene? scene)
    {
        this.sightSync = sightSync;
        this.scene = scene;
    }

    public IReadOnlyList<OutboundDelivery> HandleMove(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        var deliveries = new List<OutboundDelivery>();
        var task = NativeAppCodecs.DecodeWorldTask(body);
        var activeScene = session.ActiveScene ?? scene;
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
                    session.Position = routePoint;
                    if (session.ActiveScene is { } routeScene && session.SceneMember is { } routeMember)
                        routeScene.Move(routeMember, routeScene.Revision(routeMember), session.NextOperationId++,
                            routePoint.X, routePoint.Y, routePoint.Z);
                    return deliveries;
                }
            }
            if (session.SkillApproach is { } approach &&
                Vec3F.DistanceXZ(new Vec3F(task.X, 0, task.Z), approach.Motion.Destination) <= .001f)
                return deliveries;

            var position = new Vec3F(task.X, task.Y, task.Z);
            ulong area = task.AreaId;
            if (session.OriginalClient && session.Navigation is { } navigation)
            {
                if (!float.IsFinite(task.X) || !float.IsFinite(task.Y) || !float.IsFinite(task.Z)) return deliveries;
                float heightHint = task.Y == 0 ? session.Position.Y : task.Y;
                var placement = navigation.ResolveEntry(new RefreshMarker("movement", task.X, heightHint, task.Z, "0"));
                if (placement == null || (task.Y == 0 && heightHint != 0 && placement.Height == 0)) return deliveries;
                position = new Vec3F((float)placement.Point.X, (float)placement.Height, (float)placement.Point.Z);
                area = placement.NavigationId;
            }
            bool interruptedApproach = session.SkillApproach != null;
            session.SkillApproach = null;
            bool movedHorizontally = session.Position.X != position.X || session.Position.Z != position.Z;
            if (movedHorizontally)
            {
                if (session.OnlineCast is { } cast && IsBasicAttack(cast.Skill))
                {
                    session.OnlineCast = null;
                    session.SkillProjectiles.Clear();
                    var stop = GatewayWorldEntry.EncodeSkillStop((ushort)session.AutoId, session.Yaw, cast.Seed);
                    foreach (var viewer in allPeers.Where(viewer => viewer.InWorld && viewer.SceneId == session.SceneId &&
                        Vec3F.DistanceXZ(viewer.Position, session.Position) <= sightRadius))
                        deliveries.Add(new(viewer, 0, stop));
                }
                session.Yaw = (ushort)SkillMotionMath.WorldHeading(session.Position, position);
            }
            if (interruptedApproach)
            {
                // The destination belongs to the player's new input. Acknowledge it without a facing packet.
                deliveries.Add(new(session, 0, GatewayWorldEntry.EncodeGroundMove((ushort)session.AutoId,
                    8, position, area == 0 ? session.AreaId : area, .21f)));
            }
            session.Position = position;
            if (area != 0) session.AreaId = area;
            if (activeScene != null && session.SceneMember != null)
            {
                activeScene.Move(session.SceneMember, activeScene.Revision(session.SceneMember), session.NextOperationId++, position.X, position.Y, position.Z);
            }
        }
        SyncSightForMove(session, allPeers, sightRadius, deliveries);
        return deliveries;
    }

    private static bool IsBasicAttack(ushort skill) => skill == 2001;

    public IReadOnlyList<OutboundDelivery> HandleMoveMethod(GatewayPeerSession session, byte method,
        IReadOnlyCollection<GatewayPeerSession> allPeers, double sightRadius)
    {
        if (!session.InWorld || !session.OriginalClient) return [];
        ushort actor = (ushort)session.AutoId;
        byte[] packet = [0x71, 0x84, (byte)actor, (byte)(actor >> 8), method];
        if (method == 6) return [new(session, 0, packet)];
        session.MoveMethod = method;
        return allPeers.Where(peer => peer.InWorld && peer.SceneId == session.SceneId &&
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
            .Where(p => p.InWorld && p.SceneId == observer.SceneId && p.HandshakeState == PeerHandshakeState.Established)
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
        var remaining = allPeers
            .Where(p => p.InWorld && p.SceneId == leaving.SceneId && p.CharacterId != leaving.CharacterId && p.HandshakeState == PeerHandshakeState.Established)
            .ToArray();
        var snapshots = remaining
            .Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position))
            .ToArray();
        var byAutoId = remaining.ToDictionary(p => p.AutoId);

        foreach (var query in GatewaySight.Nearby(snapshots, [], 1_000_000.0))
        {
            if (!byAutoId.TryGetValue(query.Observer.AutoId, out var peer)) continue;
            var diff = sightSync.UpdateObserver(query);
            foreach (int leftAutoId in diff.LeftPlayers)
            {
                deliveries.Add(new OutboundDelivery(peer, 0, GatewayWorldEntry.EncodeCharacterOutOfSight((ushort)leftAutoId)));
            }
        }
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
            string.IsNullOrEmpty(peer.CharacterName) ? $"p{peer.CharacterId}" : peer.CharacterName,
            peer.VisibleEquipment,
            peer.MoveMethod);
}
