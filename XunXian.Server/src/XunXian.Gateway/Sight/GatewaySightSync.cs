namespace XunXian.Gateway.Sight;

public sealed record SightDiff(
    IReadOnlyList<int> EnteredPlayers,
    IReadOnlyList<int> LeftPlayers,
    IReadOnlyList<int> EnteredObjects,
    IReadOnlyList<int> LeftObjects);

public sealed class GatewaySightSync
{
    private readonly Dictionary<ulong, HashSet<int>> visiblePlayers = [];
    private readonly Dictionary<ulong, HashSet<int>> visibleObjects = [];

    public SightDiff UpdateObserver(SightQueryResult query)
    {
        ulong id = query.Observer.CharacterId;
        if (!visiblePlayers.TryGetValue(id, out var prevPlayers))
        {
            prevPlayers = [];
            visiblePlayers[id] = prevPlayers;
        }
        if (!visibleObjects.TryGetValue(id, out var prevObjects))
        {
            prevObjects = [];
            visibleObjects[id] = prevObjects;
        }

        var nextPlayers = query.NearbyPlayers.Keys.ToHashSet();
        var nextObjects = query.NearbyObjects.Keys.ToHashSet();

        var enteredPlayers = nextPlayers.Where(k => !prevPlayers.Contains(k)).OrderBy(k => k).ToArray();
        var leftPlayers = prevPlayers.Where(k => !nextPlayers.Contains(k)).OrderBy(k => k).ToArray();
        var enteredObjects = nextObjects.Where(k => !prevObjects.Contains(k)).OrderBy(k => k).ToArray();
        var leftObjects = prevObjects.Where(k => !nextObjects.Contains(k)).OrderBy(k => k).ToArray();

        visiblePlayers[id] = nextPlayers;
        visibleObjects[id] = nextObjects;

        return new SightDiff(enteredPlayers, leftPlayers, enteredObjects, leftObjects);
    }

    public bool Forget(ulong observer, int actor) =>
        visiblePlayers.TryGetValue(observer, out var known) && known.Remove(actor);

    public bool Sees(ulong observer, int actor) =>
        visiblePlayers.TryGetValue(observer, out var known) && known.Contains(actor);

    public void RemoveObserver(ulong characterId)
    {
        visiblePlayers.Remove(characterId);
        visibleObjects.Remove(characterId);
    }
}
