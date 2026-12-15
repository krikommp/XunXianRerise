using Node = Server.RectanglePaths.Node;

namespace Server;

static class RectanglePathsTests
{
    [Test]
    static void EncodedLookupIsSeparateFromGeometricQuadrant()
    {
        var leaf = new Node(0xe080000000000002, 2048, 0, 2, []);
        var root = new Node(0xa040000000000000, 0, 0, 3, [leaf]);
        var index = new RectanglePaths(root, [root, leaf]);
        var (state, found) = index.Lookup(leaf.AreaId);
        Check.Equal("resolved", state);
        Check.Equal(1, found!.Index);
        Check.True(ReferenceEquals(leaf, found.Node));
        Check.Equal("rectangle_id_mismatch", index.Lookup(0xa080000000000002).State);
        Check.Equal("rectangle_parent_is_leaf", index.Lookup(0xe0c0000000000008).State);

        var audit = index.Audit();
        Check.Equal(1, audit.GeometryPathMatches);
        Check.Equal(2, audit.LookupStatuses["resolved"]);
        var issue = audit.Issues.Single();
        Check.Equal("0xe080000000000002", issue.AreaIdHex);
        Check.Equal("resolved", issue.LookupState);
        Check.Equal<int?>(1, issue.RecordIndex);
        Check.True(issue.IdPath is [2] && issue.GeometryPath is [3]);
    }

    [Test]
    static void DepthBoundsAndLeadingZeroQuadrants()
    {
        Check.Equal("", RectanglePaths.RectangleIdPath(1UL << 54));
        Check.Equal("0123", RectanglePaths.RectangleIdPath((5UL << 54) | 27UL));
        Check.Equal(new string('3', 27), RectanglePaths.RectangleIdPath((29UL << 54) - 1));
        Check.True(RectanglePaths.RectangleIdPath(29UL << 54) is null);
        var root = new Node(0, 0, 0, 3, []);
        var issue = new RectanglePaths(root, [root]).Audit().Issues.Single();
        Check.Equal("rectangle_depth_unavailable", issue.LookupState);
        Check.True(issue.IdPath is null && issue.GeometryPath is [] && issue.RecordIndex is null);
    }

    [Test]
    static void EveryPrefixMustResolveUniquely()
    {
        var leaf = new Node((3UL << 54) | 1UL, 1, 2, 2, []);
        var parent = new Node(2UL << 54, 0, 1, 3, [leaf]);
        var root = new Node(1UL << 54, 0, 0, 3, [parent]);
        var complete = new RectanglePaths(root, [leaf, parent, root]);
        Check.Equal(3, complete.Audit().GeometryPathMatches);
        Check.Equal(0, complete.Lookup(leaf.AreaId).Found!.Index);
        var missing = new RectanglePaths(root, [root, leaf]);
        Check.Equal("rectangle_path_missing", missing.Lookup(leaf.AreaId).State);

        var duplicate = new RectanglePaths(root, [root, parent, parent, leaf]);
        var audit = duplicate.Audit();
        Check.Equal(3, audit.Records);
        Check.Equal(3, audit.GeometryPathMatches);
        Check.Equal(2, audit.LookupStatuses["rectangle_path_ambiguous"]);
        Check.True(audit.Issues.Count == 2 && audit.Issues.All(i => i.RecordIndex is null));
    }
}
