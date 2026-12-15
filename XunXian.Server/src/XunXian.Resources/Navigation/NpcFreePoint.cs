namespace Server;

public readonly record struct NpcFreeCell(long X, long Z);
public readonly record struct NpcFreePosition(double X, double Z)
{
    public NpcFreeCell Cell => new(checked((long)X), checked((long)Z));
}

public sealed record NpcFreeRectangle(ulong AreaId, long X, long Z, long Width, int State,
    IReadOnlyList<NpcFreeRectangle> Children)
{
    internal bool Contains(NpcFreePosition p) => X < p.X && p.X < X + Width && Z < p.Z && p.Z < Z + Width;
}

public sealed record NpcFreeNavigation(NpcFreeRectangle Root, int Depth, Func<double, double, double?> Height);
public sealed record NpcFreeAttempt(string MarkerStatus, string TemplateStatus, ulong NavigationId, NpcFreePosition Portal);
public sealed record NpcFreeOccupancy
{
    public NpcFreeCell[] Marked { get; init; } = [];
    public (NpcFreeCell Cell, int Count)[] Counts { get; init; } = [];
    public NpcFreeCell[] LineRejections { get; init; } = [];
}
public sealed record NpcFreeCheck(NpcFreeCell Cell, int Count, string Status, NpcFreePosition? TargetXz = null);
public sealed record NpcFreeRegistration(string Status, int? DummyType = null, int? BuildResult = null, int? DummyId = null);
public sealed record NpcFreeResult(string Status, IReadOnlyList<NpcFreeCheck>? CheckedCells = null,
    NpcFreeCell[]? AddedMarks = null, NpcFreePosition? Xz = null, ulong? NavigationId = null,
    NpcFreeCell? SpaceCell = null, double? TerrainY = null, NpcFreeRegistration? Registration = null);

public static class NpcFreePoint
{
    static readonly NpcFreePosition[] Offsets = [new(.25, .25), new(.75, .25), new(.75, .75), new(.25, .75)];

    public static bool HasVerifiedTypeTwoRegistration(int template, IReadOnlyDictionary<int, string[]> memberHashes) =>
        template == 6110 && memberHashes.TryGetValue(82, out var first) &&
        first is ["e5ff732cae2b2cc4a1c83bfd13a9a3d646ab1f8f08b83deae81f10d08620e218"] &&
        memberHashes.TryGetValue(83, out var second) &&
        second is ["d5a12bb3c1ac54bb690671fc08d3b9932b4f7c0d19685020708799a38631b43a"];

    public static IEnumerable<NpcFreeCell> SearchCells(long x, long z)
    {
        yield return new(x, z);
        for (int radius = 1; radius <= 4; radius++)
        {
            for (int dx = -radius; dx <= radius; dx++)
            {
                yield return new(x + dx, z - radius);
                yield return new(x + dx, z + radius);
            }
            for (int dz = 1 - radius; dz < radius; dz++)
            {
                yield return new(x - radius, z + dz);
                yield return new(x + radius, z + dz);
            }
        }
    }

    internal static NpcFreePosition Candidate(NpcFreeCell cell, int count) =>
        new(cell.X + Offsets[count].X, cell.Z + Offsets[count].Z);

    internal static NpcFreeRectangle? FindRectangle(NpcFreeRectangle node, ulong id)
    {
        int depth = (int)((id >> 54) & 127) - 1;
        if ((id & (1UL << 61)) == 0 || depth is < 0 or > 12) return null;
        for (int shift = 2 * (depth - 1); shift >= 0; shift -= 2)
        {
            int quadrant = (int)((id >> shift) & 3);
            long half = node.Width / 2;
            long x = node.X + half * (quadrant & 1);
            long z = node.Z + half * (1 - (quadrant >> 1));
            var child = node.Children.FirstOrDefault(c => c.X == x && c.Z == z);
            if (child == null) return null;
            node = child;
        }
        return node.AreaId == id ? node : null;
    }

    public static NpcFreeResult Replay(NpcFreeNavigation? navigation, NpcFreeAttempt attempt,
        NpcFreeOccupancy occupancy, int? dummyResult = null, bool typeTwoDummy = false)
    {
        var marked = occupancy.Marked.ToHashSet();
        var failures = occupancy.LineRejections.ToHashSet();
        var counts = new Dictionary<NpcFreeCell, int>();
        foreach (var (cell, count) in occupancy.Counts)
            if (count < 0 || !counts.TryAdd(cell, count))
                throw new ArgumentException("Counts require distinct cells and nonnegative integers", nameof(occupancy));
        if (dummyResult.HasValue && !typeTwoDummy)
            throw new ArgumentException("Dummy result requires verified type 2 registration", nameof(dummyResult));
        if (navigation == null || attempt.MarkerStatus != "rectangle_bound") return new("unresolved_start_navigation");
        if (attempt.TemplateStatus != "found") return new("unresolved_template");
        var node = FindRectangle(navigation.Root, attempt.NavigationId);
        if (node == null) return new("unresolved_start_navigation");
        if (navigation.Depth is < 0 or > 31) return new("unresolved_space_extent");

        long size = 1L << navigation.Depth;
        var origin = attempt.Portal.Cell;
        var trace = new List<NpcFreeCheck>();
        var added = new List<NpcFreeCell>();
        NpcFreeCell[] AddedMarks() => added.OrderBy(c => c.X).ThenBy(c => c.Z).ToArray();
        foreach (var cell in SearchCells(origin.X, origin.Z))
        {
            int count = counts.GetValueOrDefault(cell);
            if (cell.X < 0 || cell.X >= size || cell.Z < 0 || cell.Z >= size || marked.Contains(cell) || count > 3)
            {
                trace.Add(new(cell, count, "filtered"));
                continue;
            }
            if (cell == origin && count == 0)
            {
                trace.Add(new(cell, count, "original_point"));
                return Finish("found", attempt.Portal);
            }
            var target = Candidate(cell, count);
            if (failures.Contains(cell))
            {
                marked.Add(cell);
                added.Add(cell);
                trace.Add(new(cell, count, "line_rejected", target));
                continue;
            }
            if (node.State == 1 && (node.AreaId & (1UL << 62)) == 0 && node.Contains(attempt.Portal) && node.Contains(target))
            {
                trace.Add(new(cell, count, "same_rectangle_line", target));
                return Finish("found", target);
            }
            trace.Add(new(cell, count, "line_result_required", target));
            return new("line_result_required", trace, AddedMarks());
        }
        return Finish("exhausted", attempt.Portal);

        NpcFreeResult Finish(string status, NpcFreePosition point)
        {
            double? y;
            try { y = navigation.Height(point.X, point.Z); }
            catch (Exception e) when (e is KeyNotFoundException or IndexOutOfRangeException or ArgumentException or InvalidDataException)
            {
                y = null;
            }
            NpcFreeRegistration? registration = null;
            if (y == null) registration = new("terrain_height_unavailable");
            else if (typeTwoDummy)
                registration = dummyResult switch
                {
                    null => new("dummy_result_required", 2),
                    < 0 => new("dummy_failed", 2, BuildResult: -7),
                    _ => new("dummy_id_saved", 2, DummyId: dummyResult)
                };
            return new(status, trace, AddedMarks(), point, attempt.NavigationId, point.Cell, y, registration);
        }
    }
}
