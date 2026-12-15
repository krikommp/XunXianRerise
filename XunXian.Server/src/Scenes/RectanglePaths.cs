namespace Server;

internal sealed class RectanglePaths
{
    internal sealed record Node(ulong AreaId, int X, int Z, int State, IReadOnlyList<Node> Children);
    internal sealed record Match(int Index, Node Node);
    internal sealed record Issue(string AreaIdHex, string LookupState, int[]? IdPath, int[]? GeometryPath, int? RecordIndex);
    internal sealed record Report(int Records, int GeometryPathMatches, Dictionary<string, int> LookupStatuses, List<Issue> Issues);

    // One digit per quadrant preserves leading zeroes and gives paths value equality.
    readonly Dictionary<string, List<Match>> byPath = new();
    readonly Dictionary<ulong, string?> paths = new();
    readonly Dictionary<ulong, string> geometry = new();

    internal static string? RectangleIdPath(ulong areaId)
    {
        int depth = (int)((areaId >> 54) & 0x7f) - 1;
        if (depth is < 0 or > 27) return null;
        Span<char> digits = stackalloc char[depth];
        for (int i = depth - 1; i >= 0; i--)
        {
            digits[i] = (char)('0' + (int)(areaId & 3));
            areaId >>= 2;
        }
        return new string(digits);
    }

    internal RectanglePaths(Node root, IReadOnlyList<Node> nodes)
    {
        var pending = new Stack<(Node, string)>();
        pending.Push((root, ""));
        while (pending.TryPop(out var entry))
        {
            var (node, path) = entry;
            geometry[node.AreaId] = path;
            foreach (var child in node.Children)
            {
                // Stored Z increases in the opposite direction to the quadrant's Z bit.
                int quadrant = (child.X != node.X ? 1 : 0) | (child.Z == node.Z ? 2 : 0);
                pending.Push((child, path + (char)('0' + quadrant)));
            }
        }

        for (int i = 0; i < nodes.Count; i++)
        {
            var node = nodes[i];
            var path = RectangleIdPath(node.AreaId);
            paths[node.AreaId] = path;
            if (path is null) continue;
            if (!byPath.TryGetValue(path, out var matches)) byPath[path] = matches = [];
            matches.Add(new(i, node));
        }
    }

    internal (string State, Match? Found) Lookup(ulong areaId)
    {
        var path = RectangleIdPath(areaId);
        if (path is null) return ("rectangle_depth_unavailable", null);
        for (int length = 0; ; length++)
        {
            if (!byPath.TryGetValue(path[..length], out var matches)) return ("rectangle_path_missing", null);
            if (matches.Count != 1) return ("rectangle_path_ambiguous", null);
            var found = matches[0];
            if (length == path.Length)
                return found.Node.AreaId == areaId ? ("resolved", found) : ("rectangle_id_mismatch", null);
            if (found.Node.State != 3) return ("rectangle_parent_is_leaf", null);
        }
    }

    internal Report Audit()
    {
        static int[]? Steps(string? path) => path?.Select(c => c - '0').ToArray();
        var issues = new List<Issue>();
        var counts = new Dictionary<string, int>();
        int matches = 0;
        foreach (var (areaId, expected) in paths)
        {
            var (state, found) = Lookup(areaId);
            var geometric = geometry.GetValueOrDefault(areaId);
            counts[state] = counts.GetValueOrDefault(state) + 1;
            if (expected != null && expected == geometric) matches++;
            if (state != "resolved" || geometric != expected)
                issues.Add(new($"0x{areaId:x16}", state, Steps(expected), Steps(geometric), found?.Index));
        }
        return new(paths.Count, matches, counts, issues);
    }
}
