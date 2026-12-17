using XunXian.Core;
using XunXian.Protocol;
using Server;
using XunXian.Gameplay.Skills;
namespace XunXian.Runtime.Scenes;

internal sealed class OnlineMovement
{
    private readonly SceneSightSync sightSync;
    private readonly OnlineCombat combat;

    public OnlineMovement(SceneSightSync sightSync, OnlineCombat combat)
    {
        this.sightSync = sightSync;
        this.combat = combat;
    }

    public IReadOnlyList<WorldDelivery> HandleMove(
        OnlinePlayer session,
        MovementIntent task,
        IReadOnlyCollection<OnlinePlayer> allPeers,
        double sightRadius,
        double now)
    {
        var deliveries = new List<WorldDelivery>();
        if (!session.InWorld || session.CombatHealth <= 0) return [];
        var previous = session.Position;
        if (task.StopsMovement && session.Walk != null)
        {
            session.StopWalk();
            BroadcastStop(session, allPeers, deliveries);
            return deliveries;
        }
        if (task.StopsMovement && session.SkillApproach != null)
        {
            session.SkillApproach = null;
            deliveries.Add(new(session, new GroundMovement((ushort)session.AutoId,
                8, session.Position, session.AreaId, .21f)));
        }
        if (task.StartsMovement)
        {
            var position = task.Position;
            ulong area = task.AreaId;
            if (!float.IsFinite(position.X) || !float.IsFinite(position.Y) || !float.IsFinite(position.Z)) return [];
            if (session.SkillApproach is { } approach &&
                (Vec3F.DistanceXZ(position, approach.Motion.Predict(now, session.AutoId)) <= 1.5f ||
                 Vec3F.DistanceXZ(position, approach.Motion.Destination) <= .001f))
                return deliveries;

            if (session.Navigation != null)
            {
                if (combat.Rules == null) return [];
                float speed = combat.Rules.GroundSpeed(session.Appearance.Model, session.InFight ? 38 : session.MoveMethod == 1 ? 23 : 22);
                if (!session.BeginWalk(position, speed, now)) return [];
            }
            bool interruptedApproach = session.SkillApproach != null;
            session.SkillApproach = null;
            bool movedHorizontally = session.Position.X != position.X || session.Position.Z != position.Z;
            if (movedHorizontally)
            {
                if (session.OnlineCast is { } cast && OnlineSkillRules.IsMeleeBasic(cast.Skill))
                {
                    session.OnlineCast = null;
                    session.ClearSkillProjectiles();
                    var stop = new SkillStop((ushort)session.AutoId, session.Yaw, cast.Seed);
                    foreach (var viewer in allPeers.Where(viewer => viewer.InWorld && viewer.SharesScene(session) &&
                        Vec3F.DistanceXZ(viewer.Position, session.Position) <= sightRadius))
                        deliveries.Add(new(viewer, stop));
                }
            }
            if (session.Walk is {} motion)
            {
                var id = (ushort)session.AutoId;
                var facingPacket = new Facing(id, session.Yaw);
                var route = new GroundMovement(id, 1, motion.Destination, session.DestinationArea, motion.Speed);
                foreach (var viewer in allPeers.Where(p => p.InWorld && p.SharesScene(session) &&
                    (p == session ? !task.Predicted : sightSync.Sees(p.CharacterId, id))))
                {
                    if (viewer != session) deliveries.Add(new(viewer, facingPacket));
                    deliveries.Add(new(viewer, route));
                }
                return deliveries;
            }
            if (interruptedApproach)
            {
                // The destination belongs to the player's new input. Acknowledge it without a facing packet.
                deliveries.Add(new(session, new GroundMovement((ushort)session.AutoId,
                    8, position, area == 0 ? session.AreaId : area, .21f)));
            }
            session.MoveTo(position, area);
        }
        if (session.Position != previous)
        {
            var actor = (ushort)session.AutoId;
            var facing = new Facing(actor, session.Yaw);
            var move = new GroundMovement(actor, 8, session.Position, session.AreaId, 0);
            foreach (var viewer in allPeers.Where(v => v.InWorld && v.SharesScene(session) &&
                sightSync.Sees(v.CharacterId, actor) && Vec3F.DistanceXZ(v.Position, session.Position) <= sightRadius))
            {
                deliveries.Add(new(viewer, facing));
                deliveries.Add(new(viewer, move));
            }
        }
        SyncSightForMove(session, allPeers, sightRadius, deliveries);
        return deliveries;
    }


    private void BroadcastStop(OnlinePlayer peer, IReadOnlyCollection<OnlinePlayer> peers,
        List<WorldDelivery> deliveries)
    {
        var packet = new GroundMovement((ushort)peer.AutoId, 8, peer.Position, peer.AreaId, 0);
        foreach (var viewer in peers.Where(p => p.InWorld && p.SharesScene(peer) &&
            (p == peer || sightSync.Sees(p.CharacterId, peer.AutoId)))) deliveries.Add(new(viewer, packet));
    }

    public void Advance(IReadOnlyCollection<OnlinePlayer> peers, double now, double sight, List<WorldDelivery> deliveries)
    {
        foreach (var peer in peers.Where(p => p.InWorld && p.Walk != null))
        {
            if (peer.CombatHealth <= 0) peer.StopWalk();
            else if (!peer.AdvanceWalk(now)) continue;
            SyncSightForMove(peer, peers, sight, deliveries);
            if (peer.Walk == null) BroadcastStop(peer, peers, deliveries);
        }
    }

    public IReadOnlyList<WorldDelivery> HandleMoveMethod(OnlinePlayer session, byte method,
        IReadOnlyCollection<OnlinePlayer> allPeers, double sightRadius)
    {
        if (!session.InWorld || !session.UsesNativeWorldFeatures) return [];
        ushort actor = (ushort)session.AutoId;
        var packet = new MoveMethod(actor, method);
        if (method == 6) return [new(session, packet)];
        session.MoveMethod = method;
        return allPeers.Where(peer => peer.InWorld && peer.SharesScene(session) &&
            Vec3F.DistanceXZ(peer.Position, session.Position) <= sightRadius)
            .Select(peer => new WorldDelivery(peer, packet)).ToArray();
    }

    public void SyncSightForMove(
        OnlinePlayer observer,
        IReadOnlyCollection<OnlinePlayer> allPeers,
        double sightRadius,
        List<WorldDelivery> deliveries)
    {
        var onlineInScene = allPeers
            .Where(p => p.InWorld && p.SharesScene(observer))
            .ToArray();
        var snapshots = onlineInScene
            .Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position))
            .ToArray();
        var byAutoId = onlineInScene.ToDictionary(p => p.AutoId);

        foreach (var query in SceneSight.Nearby(snapshots, [], sightRadius))
        {
            if (!byAutoId.TryGetValue(query.Observer.AutoId, out var peer)) continue;
            var diff = sightSync.UpdateObserver(query);
            foreach (int enteredAutoId in diff.EnteredPlayers)
            {
                if (byAutoId.TryGetValue(enteredAutoId, out var enteredPeer))
                {
                    deliveries.Add(new WorldDelivery(peer, BuildPlayerCreate(enteredPeer)));
                    if (peer.UsesNativeWorldFeatures)
                    {
                        deliveries.Add(new WorldDelivery(peer, new CharacterCreateFollowup((ushort)enteredPeer.AutoId)));
                    }
                    if (enteredPeer.Walk is {} motion)
                        deliveries.Add(new(peer, new GroundMovement((ushort)enteredPeer.AutoId,
                            1, motion.Destination, enteredPeer.DestinationArea, motion.Speed)));
                }
            }
            foreach (int leftAutoId in diff.LeftPlayers)
            {
                deliveries.Add(new WorldDelivery(peer, new CharacterOutOfSight((ushort)leftAutoId)));
            }
        }
    }

    public void RemoveFromSight(
        OnlinePlayer leaving,
        IReadOnlyCollection<OnlinePlayer> allPeers,
        List<WorldDelivery> deliveries)
    {
        sightSync.RemoveObserver(leaving.CharacterId);
        foreach (var viewer in allPeers.Where(p => p.InWorld && p != leaving))
            if (sightSync.Forget(viewer.CharacterId, leaving.AutoId))
                deliveries.Add(new(viewer, new CharacterOutOfSight((ushort)leaving.AutoId)));
    }

    public static PlayerCreate BuildPlayerCreate(OnlinePlayer peer) =>
        new PlayerCreate(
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
