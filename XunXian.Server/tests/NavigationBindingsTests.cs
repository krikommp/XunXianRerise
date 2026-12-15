using static Server.NavigationBindings;

namespace Server;

static class NavigationBindingsTests
{
    const ulong Triangle = 0x6220000000000001;
    const ulong Rectangle = 0xe080000000000002;

    [Test]
    static void SiteCoordinatesAreHexAndSuffixIsDecimal()
    {
        Check.Equal<uint?>(0x02200000, SitelistMeshKey("02020"));
        Check.Equal<uint?>(0x0950000b, SitelistMeshKey("090511"));
        Check.Equal<uint?>(0x1fffffff, SitelistMeshKey("fFff000002147483647"));
        foreach (string id in new[] { "0905a", "0905", "0905+1", "09g50", "09052147483648", "09050\n" })
            Check.True(SitelistMeshKey(id) is null, id);
        Check.Equal(Triangle, TriangleAreaId(0x02200000, 1, true));
        Check.Equal(0x22200000ffffffffUL, TriangleAreaId(0x02200000, uint.MaxValue, false));
    }

    [Test]
    static void DirectedRelationsRetainOffsetsAndShareEndpoints()
    {
        var leaf = new RectanglePaths.Node(Rectangle, 0, 0, 2, []);
        var root = new RectanglePaths.Node(0xa040000000000000, 0, 0, 3, [leaf]);
        var components = new Components([new("02020", "raw"), new("02020")],
            new(root, [root, leaf], [4096, 2048], [0, 42]),
            [(Triangle, Rectangle), (Rectangle, Triangle), (Triangle, Rectangle),
             (Triangle + 8, Rectangle), (0x6330000000000001, Rectangle + 1), (Triangle - 1, Rectangle)],
            new Dictionary<string, Mesh> { ["area/02020.dnm"] = new(3, [2, 1, 1]) });
        var result = BindComponents(17, components, auditRectangles: true);
        Check.Equal(17, result.SceneId);
        Check.Equal(new SiteRow(0, "02020", "area/02020.dnm", "loaded", "raw", "0x02200000"), result.Sites[0]);
        Check.Equal(2, result.RectanglePaths!.GeometryPathMatches);
        Check.Equal(3, result.EndpointStatuses["resolved"]);
        var rows = result.Relations!;
        Check.Equal(6, rows.Length);
        Check.Equal(35, rows[2].ByteOffset);
        var face = rows[0].From;
        var rect = rows[0].To;
        Check.True(ReferenceEquals(face, rows[1].To) && ReferenceEquals(rect, rows[1].From));
        Check.True(ReferenceEquals(face, rows[2].From));
        Check.True(face is { MeshId: "02020", FaceInLinkList: true, LinkIndex: 1, LinkByteOffset: 29 });
        Check.Equal("0x6220000000000001", face.CanonicalFaceIdHex);
        Check.True(rect is { Index: 1, Xz: [0, 0], Width: 2048, NodeState: 2, ByteOffset: 19, TrailingByte: 42 });
        Check.Equal("face_out_of_range", rows[3].From.State);
        Check.Equal("mesh_key_missing", rows[4].From.State);
        Check.Equal("rectangle_path_missing", rows[4].To.State);
        Check.True(rows[5].From is { FaceInLinkList: false, LinkIndex: null, LinkByteOffset: null });
        Check.Equal("0x2220000000000000", rows[5].From.CanonicalFaceIdHex);
    }

    [Test]
    static void MissingComponentsAndCollidingMeshKeysRemainDistinct()
    {
        Check.True(BindComponents(17, new()).Relations is null);
        Check.True(BindComponents(17, new(SerializedEdges: [])).Relations is []);
        var data = new Components(SerializedEdges: [(Triangle, Rectangle)]);
        var row = BindComponents(17, data).Relations!.Single();
        Check.Equal("sitelist_unavailable", row.From.State);
        Check.Equal("recttree_unavailable", row.To.State);
        var missing = BindComponents(17, data with { Sites = [new("02020"), new("0905a")] });
        Check.Equal("key_unverified", missing.Sites[1].State);
        Check.Equal("mesh_unavailable", missing.Relations!.Single().From.State);
        var ambiguous = BindComponents(17, data with { Sites = [new("02020"), new("020200"), new("02020")] });
        Check.True(ambiguous.Relations!.Single().From is
            { State: "mesh_key_ambiguous", MeshIds: ["02020", "020200"] });
    }
}
