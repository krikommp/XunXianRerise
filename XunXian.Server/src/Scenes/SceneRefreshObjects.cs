namespace Server;

public readonly record struct NpcSource(int Area, int Line, int Attempt);
public sealed record NpcDefinition(int Template, int Appearance, string Name, int Level, int? ManaRatio);
public sealed record SceneNpc(int Id, NpcSource Source, NpcDefinition Definition, RefreshPlacement Placement, int? PortalYaw = null, int RespawnSeconds = 0, int Generation = 0);
public sealed record SpawnResult(string State, SceneNpc? Object = null, int? RejectedId = null);

public sealed partial class SceneRefreshObjects
{
    private readonly Dictionary<NpcSource,SceneNpc> completed = [];
    private readonly Dictionary<NpcFreeCell,int> counts = [];
    private int next = 1;

    public SceneNpc[] Query(int area) => present.Values.Where(o => o.Source.Area == area).ToArray();

    public SpawnResult InitializeRegistered(NpcSource source, NpcDefinitions definitions, int template,
        ulong navigationId, NpcFreePosition portal, NpcFreeNavigation nav, int? yaw = null, int respawnSeconds = 0)
    {
        if (completed.TryGetValue(source, out var old)) return new("already_initialized", old);
        if (NpcFreePoint.FindRectangle(nav.Root, navigationId) == null) return new("navigation_unresolved");
        var definition = definitions.Resolve(template);
        if (definition == null) return new("object_definition_unavailable");
        return Initialize(source, definition, new("rectangle_bound", "found", navigationId, portal), nav, yaw: yaw, respawnSeconds:respawnSeconds);
    }

    public SpawnResult Initialize(NpcSource source, NpcDefinition? definition, NpcFreeAttempt attempt,
        NpcFreeNavigation? navigation, bool rejectSpace = false,
        Func<NpcFreeRectangle,NpcFreePosition,NpcFreePosition,NpcFreeRectangle?>? trace = null, int? yaw = null, int respawnSeconds = 0)
    {
        if (completed.TryGetValue(source, out var old)) return new("already_initialized", old);
        if (navigation == null || attempt.MarkerStatus != "rectangle_bound") return new("navigation_unresolved");
        if (definition == null || attempt.TemplateStatus != "found") return new("object_definition_unavailable");
        if (RefreshPlacement.Sample(navigation, attempt.Portal) is not double y) return new("terrain_height_unavailable");
        var placement = new RefreshPlacement(attempt.Portal, attempt.NavigationId, y, "original_point");
        if (counts.ContainsKey(attempt.Portal.Cell))
        {
            placement = RefreshPlacement.Find(navigation, attempt.NavigationId, attempt.Portal, counts, trace);
            if (placement == null) return new("occupied_cell_branch_unavailable");
        }
        return Register(source, definition, placement, rejectSpace, yaw, respawnSeconds);
    }

    public SpawnResult InitializeMesh(NpcSource source, NpcDefinition? definition, ulong navigationId,
        NpcFreePosition point, double? faceHeight, bool rejectSpace = false, int? yaw = null, int respawnSeconds = 0)
    {
        if (completed.TryGetValue(source, out var old)) return new("already_initialized", old);
        if (definition == null) return new("object_definition_unavailable");
        if (faceHeight is not double y || !double.IsFinite(y)) return new("mesh_height_unavailable");
        if (counts.ContainsKey(point.Cell)) return new("occupied_cell_branch_unavailable");
        return Register(source, definition, new(point, navigationId, y, "archive_mesh"), rejectSpace, yaw, respawnSeconds);
    }

    private SpawnResult Register(NpcSource source, NpcDefinition definition, RefreshPlacement placement, bool rejectSpace, int? yaw, int respawnSeconds)
    {
        int id = next++;
        if (rejectSpace) return new("space_rejected", RejectedId:id);
        var npc = new SceneNpc(id, source, definition, placement, yaw, respawnSeconds);
        var cell = placement.Point.Cell;
        counts[cell] = counts.GetValueOrDefault(cell) + 1;
        completed.Add(source, npc);
        present.Add(id,npc);
        return new("initialized", npc);
    }
}
