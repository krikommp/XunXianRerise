using System.Globalization;

namespace Server;

internal static class NavigationBindings
{
    internal sealed record Site(string Id, string? RawLine = null);
    internal sealed record Mesh(int FaceCount, IReadOnlyList<int> Links);
    internal sealed record Tree(RectanglePaths.Node Root, IReadOnlyList<RectanglePaths.Node> Nodes,
        IReadOnlyList<int> Widths, IReadOnlyList<byte> TrailingBytes);
    internal sealed record Components(IReadOnlyList<Site>? Sites = null, Tree? RectTree = null,
        IReadOnlyList<(ulong From, ulong To)>? SerializedEdges = null,
        IReadOnlyDictionary<string, Mesh>? MeshesByMember = null);

    internal sealed record SiteRow(int SiteIndex, string MeshId, string Member, string State, string? RawLine, string? MeshKeyHex);
    internal sealed record Endpoint(string AreaIdHex, string Kind, string State,
        string? MeshKeyHex = null, uint? FaceIndex = null, string[]? MeshIds = null,
        string? MeshId = null, string? Member = null, bool? FaceInLinkList = null,
        int? LinkIndex = null, int? LinkByteOffset = null, string? CanonicalFaceIdHex = null,
        int? Index = null, int[]? Xz = null, int? Width = null, int? NodeState = null,
        int? ByteOffset = null, byte? TrailingByte = null);
    internal sealed record Relation(int Index, int ByteOffset, Endpoint From, Endpoint To);
    internal sealed record Report(int SceneId, List<SiteRow> Sites, Dictionary<string, int> EndpointStatuses,
        Relation[]? Relations, RectanglePaths.Report? RectanglePaths)
    {
        public string Scope => "offline_mode0_relation_bindings";
    }

    internal static uint? SitelistMeshKey(string identifier)
    {
        if (identifier.Length < 5) return null;
        var id = identifier.AsSpan();
        if (!byte.TryParse(id[..2], NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out var x) ||
            !byte.TryParse(id[2..4], NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out var z) ||
            id[..4].Contains('\0') || id[4..].ContainsAnyExceptInRange('0', '9') ||
            !int.TryParse(id[4..], NumberStyles.None, CultureInfo.InvariantCulture, out var suffix)) return null;
        return (uint)((((x << 4 | z) & 0x1ff) << 20) | (suffix & 0xfffff));
    }

    internal static ulong TriangleAreaId(uint meshKey, uint faceIndex, bool linked) =>
        (linked ? 1UL << 62 : 0UL) | (1UL << 61) | ((ulong)meshKey << 32) | faceIndex;

    internal static Report BindComponents(int sceneId, Components components, bool auditRectangles = false)
    {
        var tree = components.RectTree;
        var rectangles = tree is null ? null : new RectanglePaths(tree.Root, tree.Nodes);
        var meshes = new Dictionary<uint, Dictionary<string, string>>();
        var sites = new List<SiteRow>();
        foreach (var site in components.Sites ?? [])
        {
            if (site.Id.Length == 0 || !site.Id.All(char.IsAsciiHexDigit))
                throw new ArgumentException("Mesh ID must be hexadecimal", nameof(components));
            string member = $"area/{site.Id}.dnm";
            var key = SitelistMeshKey(site.Id);
            string state = key is null ? "key_unverified" :
                components.MeshesByMember?.ContainsKey(member) == true ? "loaded" : "mesh_unavailable";
            sites.Add(new(sites.Count, site.Id, member, state, site.RawLine, key is null ? null : $"0x{key:x8}"));
            if (key is not uint value) continue;
            if (!meshes.TryGetValue(value, out var choices)) meshes[value] = choices = new();
            choices[site.Id] = member;
        }

        Endpoint Resolve(ulong id)
        {
            string hex = $"0x{id:x16}";
            if ((id & (1UL << 63)) != 0)
            {
                if (tree is null || rectangles is null) return new(hex, "rectangle", "recttree_unavailable");
                var (state, match) = rectangles.Lookup(id);
                if (match is null) return new(hex, "rectangle", state);
                var (index, node) = match;
                return new(hex, "rectangle", state, Index: index, Xz: [node.X, node.Z], Width: tree.Widths[index],
                    NodeState: node.State, ByteOffset: 3 + 16 * index, TrailingByte: tree.TrailingBytes[index]);
            }

            uint key = (uint)((id >> 32) & 0x1fffffff), face = unchecked((uint)id);
            var triangle = new Endpoint(hex, "triangle", "sitelist_unavailable", $"0x{key:x8}", face);
            if (components.Sites is null) return triangle;
            if (!meshes.TryGetValue(key, out var choices)) return triangle with { State = "mesh_key_missing" };
            if (choices.Count != 1) return triangle with { State = "mesh_key_ambiguous", MeshIds = choices.Keys.ToArray() };
            var (name, member) = choices.Single();
            triangle = triangle with { MeshId = name, Member = member, State = "mesh_unavailable" };
            if (components.MeshesByMember?.GetValueOrDefault(member) is not Mesh mesh) return triangle;
            if (face >= mesh.FaceCount) return triangle with { State = "face_out_of_range" };
            int? link = null;
            for (int i = 0; i < mesh.Links.Count; i++)
                if (mesh.Links[i] == face) { link = i; break; }
            return triangle with
            {
                State = "resolved", FaceInLinkList = link.HasValue, LinkIndex = link, LinkByteOffset = 27 + 2 * link,
                CanonicalFaceIdHex = $"0x{TriangleAreaId(key, face, link.HasValue):x16}"
            };
        }

        // Keep duplicate edges in serialized order, counting each distinct endpoint ID once.
        var endpoints = new Dictionary<ulong, Endpoint>();
        var statuses = new Dictionary<string, int>();
        Endpoint Bind(ulong id)
        {
            if (endpoints.TryGetValue(id, out var endpoint)) return endpoint;
            endpoints[id] = endpoint = Resolve(id);
            statuses[endpoint.State] = statuses.GetValueOrDefault(endpoint.State) + 1;
            return endpoint;
        }
        var rows = components.SerializedEdges?.Select((edge, i) =>
            new Relation(i, 3 + 16 * i, Bind(edge.From), Bind(edge.To))).ToArray();
        return new(sceneId, sites, statuses, rows, auditRectangles ? rectangles?.Audit() : null);
    }
}
