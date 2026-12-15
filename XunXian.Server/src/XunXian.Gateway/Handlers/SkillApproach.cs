using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Handlers;

public sealed partial class CombatPacketHandler
{
    private IReadOnlyList<OutboundDelivery>? TryBeginApproach(GatewayPeerSession peer, WorldSkillTaskCommand request, Target target,
        float reach, double now, double sight, IReadOnlyCollection<GatewayPeerSession> peers)
    {
        if (peer.Navigation is not { } navigation || reach <= 0) return null;
        var start = peer.Position;
        var goal = target.Position;
        float distance = Vec3F.DistanceXZ(start, goal);
        float ratio = (distance - .9f * reach) / distance;
        var desired = new NpcFreePosition(start.X + ratio * (goal.X - start.X), start.Z + ratio * (goal.Z - start.Z));
        var origin = navigation.ResolveEntry(new RefreshMarker("approach", start.X, start.Y, start.Z, "0"));
        if (origin == null || navigation.Resolver.GroundSegment(origin, desired) is not { } destination) return null;
        var end = PositionOf(destination);
        if (Vec3F.DistanceXZ(end, target.Position) > reach) return null;

        float speed;
        try { speed = onlineSkills!.GroundSpeed(peer.Appearance.Model, peer.InFight ? 38 : peer.MoveMethod == 1 ? 23 : 22); }
        catch (Exception error) when (error is InvalidDataException or FormatException or OverflowException) { return null; }
        if (!float.IsFinite(speed) || speed <= 0) return null;

        var motion = new GroundMotion(start, end, speed, GroundMotion.UpdateCount(now, peer.AutoId));
        peer.SkillApproach = new(request, target, motion, destination, sight);
        ushort actor = (ushort)peer.AutoId;
        var deliveries = new List<OutboundDelivery>
        {
            new(peer, 0, GatewayWorldEntry.EncodeGroundMove(actor, 8, start, origin.NavigationId, .21f)),
            new(peer, 0, GatewayWorldEntry.EncodeSkillStop(actor, peer.Yaw)),
        };
        peer.Yaw = (ushort)SkillMotionMath.WorldHeading(start, end);
        var move = GatewayWorldEntry.EncodeGroundMove(actor, 1, end, destination.NavigationId, speed);
        foreach (var viewer in Viewers(peer, peers, sight)) deliveries.Add(new(viewer, 0, move));
        if (TraceSkills) Console.WriteLine($"{DateTimeOffset.Now:O} CAST approach peer={peer.PeerSlot} skill={request.SkillId}");
        return deliveries;
    }

    private void AdvanceSkillApproach(GatewayPeerSession peer, IReadOnlyCollection<GatewayPeerSession> peers,
        double now, List<OutboundDelivery> deliveries)
    {
        if (peer.SkillApproach is not { } approach) return;
        bool targetPresent = approach.Target.Present(peer);
        var point = targetPresent ? approach.Motion.Advance(now, peer.AutoId) : null;
        if (targetPresent && point == null) return;
        bool arrived = point == approach.Motion.Destination;
        var placement = arrived ? approach.Destination : point is { } current
            ? peer.Navigation?.ResolveEntry(new RefreshMarker("approach", current.X, current.Y, current.Z, "0")) : null;
        if (placement != null)
        {
            peer.Position = PositionOf(placement);
            peer.AreaId = placement.NavigationId;
        }
        if (placement != null && targetPresent && !arrived) return;

        peer.SkillApproach = null;
        if (peer.ActiveScene is { } scene && peer.SceneMember is { } member)
            scene.Move(member, scene.Revision(member), peer.NextOperationId++, peer.Position.X, peer.Position.Y, peer.Position.Z);
        var stop = GatewayWorldEntry.EncodeGroundMove((ushort)peer.AutoId, 8, peer.Position, peer.AreaId, .21f);
        foreach (var viewer in Viewers(peer, peers, approach.Sight)) deliveries.Add(new(viewer, 0, stop));
        if (placement != null && targetPresent)
            deliveries.AddRange(BeginOnlineCast(peer, approach.Request, peers, approach.Sight));
        else
            deliveries.AddRange(RejectSkill(peer, approach.Request.SkillId, "approach interrupted", 0x94));
    }

    private static Vec3F PositionOf(RefreshPlacement placement) =>
        new((float)placement.Point.X, (float)placement.Height, (float)placement.Point.Z);
}
