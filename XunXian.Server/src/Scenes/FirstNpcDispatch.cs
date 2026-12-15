namespace Server;

public sealed record NpcMarker(ulong NavigationId, NpcFreePosition Portal, double? MeshHeight = null, bool Mesh = false, int? PortalYaw = null, string? Failure = null);
public sealed record NpcRefreshRow(int Line, int Count, bool RandomMarkers, int[] Candidates, NpcMarker?[] XmlMarkers, float Distance = 0, int RespawnSeconds = 0);
public sealed record NpcSelection(NpcSource Source, int Template, int? Ordinal, NpcMarker? Marker, int RespawnSeconds = 0);

// Ordinary immediate rows with resolved marker coordinates. Draw streams span all rows in an area.
public static class FirstNpcDispatch
{
    public static NpcSelection[] Plan(int area, IEnumerable<NpcRefreshRow> rows, int[] candidates, int[] markers,
        int[]? directions = null, NpcFreeNavigation? nav = null, IReadOnlySet<ulong>? blocked = null)
    {
        int c = 0, m = 0, d = 0;
        static int Draw(int[] stream, ref int cursor, int length)
        {
            if (cursor >= stream.Length || stream[cursor] < 0) throw new ArgumentException("Missing or invalid draw");
            return stream[cursor++] % length;
        }
        List<NpcSelection> result = [];
        foreach (var row in rows)
        {
            int n = row.XmlMarkers.Length;
            if (n == 0 && !row.RandomMarkers) continue;
            for (int i = 0; i < row.Count; i++)
            {
                int template = row.Candidates.Length == 0 ? 0 : row.Candidates[Draw(candidates, ref c, row.Candidates.Length)];
                int? ordinal = n == 0 ? null : row.RandomMarkers ? Draw(markers, ref m, n) : (i + 1) % Math.Min(n,254);
                var point = ordinal is int index ? row.XmlMarkers[n - 1 - index] : null;
                if (row.Distance > 0)
                {
                    if (directions == null || nav == null || d >= directions.Length || directions[d] < 0)
                        throw new ArgumentException("Missing direction input");
                    int draw = directions[d++];
                    if (point is { Failure: null }) point = RectangleTravel.Move(nav,point,row.Distance,draw,blocked);
                }
                result.Add(new(new(area,row.Line,i),template,ordinal,point,row.RespawnSeconds));
            }
        }
        if (c != candidates.Length || m != markers.Length || d != (directions?.Length ?? 0)) throw new ArgumentException("Unused draws");
        return result.ToArray();
    }

    public static SpawnResult[] Run(SceneRefreshObjects objects, NpcDefinitions definitions, NpcFreeNavigation navigation,
        int area, IEnumerable<NpcRefreshRow> rows, int[] candidates, int[] markers,
        int[]? directions = null, IReadOnlySet<ulong>? blocked = null)
    {
        var plan = Plan(area, rows, candidates, markers, directions, navigation, blocked);
        return plan.Select(s => s.Marker switch
        {
            null => new SpawnResult("navigation_unresolved"),
            { Failure: string reason } => new SpawnResult(reason),
            { Mesh:true } p => objects.InitializeMesh(s.Source, definitions.Resolve(s.Template), p.NavigationId, p.Portal, p.MeshHeight, yaw: p.PortalYaw, respawnSeconds:s.RespawnSeconds),
            var p => objects.InitializeRegistered(s.Source, definitions, s.Template, p.NavigationId, p.Portal, navigation, p.PortalYaw,s.RespawnSeconds)
        }).ToArray();
    }
}
