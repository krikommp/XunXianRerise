namespace Server;

public sealed record RefreshPlacement(NpcFreePosition Point, ulong NavigationId, double Height, string Method)
{
    // First refresh uses half-open bounds, unlike the strict line probe in NpcFreePoint.Replay.
    private static bool Inside(NpcFreeRectangle node, NpcFreePosition p) =>
        p.X >= node.X && p.X < node.X + node.Width && p.Z >= node.Z && p.Z < node.Z + node.Width;

    public static RefreshPlacement? Find(NpcFreeNavigation nav, ulong id, NpcFreePosition origin,
        IReadOnlyDictionary<NpcFreeCell,int> counts,
        Func<NpcFreeRectangle,NpcFreePosition,NpcFreePosition,NpcFreeRectangle?>? trace = null)
    {
        var start = NpcFreePoint.FindRectangle(nav.Root, id);
        if (nav.Depth is < 0 or > 31 || start is not { State: 1 } || (id & (1UL << 62)) != 0 || !Inside(start, origin)) return null;
        long size = 1L << nav.Depth;
        foreach (var cell in NpcFreePoint.SearchCells(origin.Cell.X, origin.Cell.Z))
        {
            if (cell.X < 0 || cell.Z < 0 || cell.X >= size || cell.Z >= size) continue;
            int count = counts.GetValueOrDefault(cell);
            if (count > 3) continue;
            var p = NpcFreePoint.Candidate(cell, count);
            var dest = Inside(start, p) ? start : trace?.Invoke(start, origin, p);
            if (dest == null) continue;
            if (Sample(nav, p) is double height)
                return new(p, dest.AreaId, height, dest.AreaId == id ? "same_rectangle_line" : "crossed_rectangle_line");
        }
        return Sample(nav, origin) is double y ? new(origin, id, y, "exhausted_keep_origin") : null;
    }

    internal static double? Sample(NpcFreeNavigation nav, NpcFreePosition point)
    {
        try { return nav.Height(point.X, point.Z) is double y && double.IsFinite(y) ? y : null; }
        catch (Exception e) when (e is ArgumentException or InvalidDataException or KeyNotFoundException or IndexOutOfRangeException) { return null; }
    }
}
