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
        if (task.Task == 4 && session.SkillApproach != null)
        {
            // The native client echoes the server-issued approach path as 0x4A/0x04.
            // Do not interpret those samples as new movement input or cancel the approach cast.
            return deliveries;
        }
        if (task.Task == 4)
        {
            session.SkillApproach = null;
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
            bool movedHorizontally = session.Position.X != position.X || session.Position.Z != position.Z;
            if (movedHorizontally)
            {
                session.SkillApproach = null;
                session.OnlineCast = null;
                session.SkillProjectiles.Clear();
                session.Yaw = (ushort)SkillMotionMath.WorldHeading(session.Position, position);
                var stop = GatewayWorldEntry.EncodeSkillStop((ushort)session.AutoId, session.Yaw);
                foreach (var viewer in allPeers.Where(viewer => viewer.InWorld && viewer.SceneId == session.SceneId))
                    deliveries.Add(new(viewer, 0, stop));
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
