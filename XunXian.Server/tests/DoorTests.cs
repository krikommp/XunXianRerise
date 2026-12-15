namespace Server;

public static class DoorTests
{
    private const uint Empty = uint.MaxValue;

    // Decoded mesh_fixture(reverse=0xffffffff) from test_scene_resources.py.
    private static DoorMesh Gate() => new("a1", [[0, 1, 2], [1, 0, 3]],
        [[1, Empty, Empty], [Empty, Empty, Empty]], [new("gate", 0, 1)], [""]);

    [Test]
    public static void DoorRequiresBothLinksAndCanRepairAnAsymmetricPair()
    {
        var mesh = Gate();
        var state = new SceneDoorState([mesh]);
        var initial = state.DoorByName("gate");
        Check.True(!initial.Open);
        Check.Equal(new DoorSlot(0, 0, 1), initial.Slots[0]);
        Check.Equal(new DoorSlot(1, 0, Empty), initial.Slots[1]);
        Check.True(ReferenceEquals(mesh, state.MeshWithCurrentNeighbors("a1")));
        var opened = state.Door("a1", "gate", closed: false);
        Check.True(opened.Open);
        Check.Equal(0u, opened.FaceNeighbors[1][0]);
        Check.Equal(Empty, initial.FaceNeighbors[1][0]);
        Check.Equal(Empty, mesh.Neighbors[1][0]);
        opened.FaceNeighbors[1][0] = Empty;
        Check.True(state.DoorByName("gate").Open);
    }

    [Test]
    public static void DoorChangesOnlyTheSelectedSceneAndEdge()
    {
        // Synthetic triangles with the slot layout from verify_directory_door_state.
        const string name = "taizi4_dzc_men";
        var mesh = new DoorMesh("01010", [[1, 0, 4], [2, 3, 5], [0, 1, 2], [2, 1, 3]],
            [[2, Empty, Empty], [3, Empty, Empty], [0, 3, Empty], [2, Empty, 1]],
            [new("dzc_men\0padding", 2, 3), new("side", 0, 2)], ["taizi4_", "alias_"]);
        var state = new SceneDoorState([mesh]);
        var peer = new SceneDoorState([mesh]);
        var initial = state.Door("01010", name);
        Check.True(initial.Open);
        Check.Equal(new DoorSlot(2, 1, 3), initial.Slots[0]);
        Check.Equal(new DoorSlot(3, 0, 2), initial.Slots[1]);
        var closed = state.DoorByName(name, closed: true);
        Check.True(!closed.Open);
        Check.True(closed.FaceNeighbors[0].SequenceEqual(new uint[] { 0, Empty, Empty }));
        Check.True(closed.FaceNeighbors[1].SequenceEqual(new uint[] { Empty, Empty, 1 }));
        Check.Equal(Empty, state.MeshWithCurrentNeighbors("01010").Neighbors[2][1]);
        Check.True(peer.DoorByName(name).Open);
        state.DoorByName("alias_side", closed: true);
        Check.True(!state.DoorByName(name).Open);
        Check.True(state.DoorByName("alias_dzc_men", closed: false).Open);
        Check.True(!state.DoorByName("taizi4_side").Open);
        Check.True(peer.DoorByName("taizi4_side").Open);
    }

    private static void Reject<T>(Action action) where T : Exception
    {
        try { action(); }
        catch (T) { return; }
        throw new Exception($"Expected {typeof(T).Name}");
    }

    [Test]
    public static void DoorRejectsMissingAmbiguousAndInvalidMatchesBeforeMutation()
    {
        var mesh = Gate();
        var state = new SceneDoorState([mesh, mesh with { MeshId = "b2" }]);
        Reject<ArgumentException>(() => state.Door("../a1", "gate"));
        Reject<KeyNotFoundException>(() => state.Door("02015", "gate"));
        Reject<KeyNotFoundException>(() => state.Door("a1", "Gate"));
        Reject<KeyNotFoundException>(() => state.DoorByName("gate", false));
        Check.True(!state.Door("a1", "gate").Open);
        var unlisted = new SceneDoorState([mesh with { Prefixes = [] }]);
        Reject<KeyNotFoundException>(() => unlisted.DoorByName("gate"));
        var invalid = mesh with { Doors = [new("gate", 0, 1), new("gate", 0, 1),
            new("same", 1, 1), new("outside", 1, 40), new(null, 0, 1)] };
        var broken = new SceneDoorState([invalid]);
        foreach (string name in new[] { "gate", "same", "outside" })
            Reject<InvalidOperationException>(() => broken.DoorByName(name, false));
        Reject<KeyNotFoundException>(() => broken.DoorByName(""));
        Check.True(ReferenceEquals(invalid, broken.MeshWithCurrentNeighbors("a1")));
    }
}
