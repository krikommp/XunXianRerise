using XunXian.Core;
using XunXian.Protocol;
using Server;
using XunXian.Gameplay.Skills;

namespace XunXian.Runtime.Scenes;

public sealed partial class OnlineCombat
{
    private IReadOnlyList<WorldDelivery>? TryBeginApproach(OnlinePlayer peer, CastIntent request, Target target,
        float reach, double now, double sight, IReadOnlyCollection<OnlinePlayer> peers, SkillSelection selection)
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
        try { speed = selection.Rules.GroundSpeed(peer.Appearance.Model, peer.InFight ? 38 : peer.MoveMethod == 1 ? 23 : 22); }
        catch (Exception error) when (error is InvalidDataException or FormatException or OverflowException) { return null; }
        if (!float.IsFinite(speed) || speed <= 0) return null;

        var motion = new GroundMotion(start, end, speed, GroundMotion.UpdateCount(now, peer.AutoId));
        peer.StopWalk();
        peer.SkillApproach = new(request, target, motion, destination, sight, selection.Retain());
        ushort actor = (ushort)peer.AutoId;
        var deliveries = new List<WorldDelivery>
        {
            new(peer, new GroundMovement(actor, 8, start, origin.NavigationId, .21f)),
            new(peer, new SkillStop(actor, peer.Yaw)),
        };
        peer.Yaw = (ushort)SkillMotionMath.WorldHeading(start, end);
        var move = new GroundMovement(actor, 1, end, destination.NavigationId, speed);
        foreach (var viewer in Viewers(peer, peers, sight)) deliveries.Add(new(viewer, move));
        return deliveries;
    }

    private void AdvanceSkillApproach(OnlinePlayer peer, IReadOnlyCollection<OnlinePlayer> peers,
        double now, List<WorldDelivery> deliveries)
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
            peer.MoveTo(PositionOf(placement), placement.NavigationId);
        }
        if (placement != null && targetPresent && !arrived) return;

        using var selection = approach.Selection.Retain();
        peer.SkillApproach = null;
        var stop = new GroundMovement((ushort)peer.AutoId, 8, peer.Position, peer.AreaId, .21f);
        foreach (var viewer in Viewers(peer, peers, approach.Sight)) deliveries.Add(new(viewer, stop));
        if (placement != null && targetPresent)
            deliveries.AddRange(BeginOnlineCast(peer, approach.Request, peers, approach.Sight, now, selection));
        else
            deliveries.AddRange(RejectSkill(peer, approach.Request.SkillId, "approach interrupted", SkillRejection.TargetUnavailable));
    }

    private static Vec3F PositionOf(RefreshPlacement placement) =>
        new((float)placement.Point.X, (float)placement.Height, (float)placement.Point.Z);
}
