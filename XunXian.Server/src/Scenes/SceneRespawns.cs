namespace Server;

public sealed partial class World
{
    internal IEnumerable<NpcFreePosition> OnlinePositions()
    {
        foreach (var actor in actors.Values)
            if (actor.Online && actor.Exact is { } xyz)
                yield return new(xyz[0],xyz[2]);
    }
}

public sealed partial class SavedScene
{
    public SceneNpc[] RespawnDue(double now)
    {
        ObjectDisposedException.ThrowIf(disposed,this);
        var nav = navigation ?? throw new InvalidOperationException("navigation not attached");
        return RespawnDue(now,nav.Resolver.GroundSegment);
    }

    public SceneNpc[] RespawnDue(double now, Func<RefreshPlacement,NpcFreePosition,RefreshPlacement?> groundSegment)
    {
        ObjectDisposedException.ThrowIf(disposed,this);
        return Refresh.RespawnDue(now,world.OnlinePositions(),groundSegment);
    }
}
