namespace Server;

public static class StillDoorTests
{
    private const uint Empty = SceneDoorState.EmptyNeighbor;
    private static DoorMesh Gate() => new("a1", [[0, 1, 2], [1, 0, 3]],
        [[Empty, Empty, Empty], [Empty, Empty, Empty]], [new("entry", 0, 1)], [""]);

    private static StillDoorResult Apply(SceneDoorState? doors, string still = "7\t74*75",
        string leaf = "entry\t8", string? state = "8\t\t\t2")
    {
        string root = Directory.CreateTempSubdirectory().FullName;
        try
        {
            void Put(string name, string text) => File.WriteAllText(Path.Combine(root, name + ".txt"), text + "\n");
            Put("index_list", "hdr\na\t87\tstill\t0\t0\t0\t1\nb\t503\tleaf\t0\t0\t0\t1" +
                (state == null ? "" : "\nc\t504\tstate\t0\t0\t0\t1"));
            Put("still", "10\t\t\t\t" + still);
            Put("leaf", "74\t\t" + leaf);
            if (state != null) Put("state", state);
            return StillDoor.Apply(ResourceCatalog.Read(root), 10, doors);
        }
        finally { Directory.Delete(root, true); }
    }

    [Test]
    public static void StillDoorUsesFirstLeafAndPreservesNonzeroState()
    {
        var doors = new SceneDoorState([Gate()]);
        Check.Equal(new StillDoorResult(2, true, "door_state_applied"), Apply(doors));
        Check.True(doors.DoorByName("entry").Open);
    }

    [Test]
    public static void StillDoorDefaultsClosedForAbsentOrEmptyState()
    {
        var doors = new SceneDoorState([Gate()]);
        foreach (string? state in new string?[] { null, "9\t\t\t2", "8\t\t\t", "8\t\t\t0" })
        {
            doors.DoorByName("entry", closed: false);
            Check.Equal(new StillDoorResult(0, true, "door_state_applied"), Apply(doors, state: state));
            Check.True(doors.DoorByName("entry").Slots.All(slot => slot.Target == Empty));
        }
        Check.Equal(new StillDoorResult(0, true, "door_state_applied"), Apply(doors, leaf: "entry\t", state: "0\t\t\t2"));
    }

    [Test]
    public static void StillDoorRejectsInvalidRequestsWithoutClosingDoor()
    {
        var doors = new SceneDoorState([Gate()]);
        doors.DoorByName("entry", closed: false);
        var failed = new StillDoorResult(0, false, "door_request_failed");
        foreach (string still in new[] { "6\t74", "7", "7\tbad*74", "7\t75*74" })
            Check.Equal(failed, Apply(doors, still: still));
        foreach (string leaf in new[] { "\t8", "entry", "entry\tbad" })
            Check.Equal(failed, Apply(doors, leaf: leaf));
        foreach (string state in new[] { "8\t\t", "8\t\t\tbad", "8\t\t\t2147483648" })
            Check.Equal(failed, Apply(doors, state: state));
        Check.True(doors.DoorByName("entry").Open);
    }

    [Test]
    public static void StillDoorKeepsResolvedStateOnApplicationFailure()
    {
        var failed = new StillDoorResult(2, false, "door_application_failed");
        Check.Equal(failed, Apply(null));
        Check.Equal(failed, Apply(new SceneDoorState([])));
        var invalid = Gate() with { Doors = [new("entry", 0, 0)] };
        Check.Equal(failed, Apply(new SceneDoorState([invalid])));
    }
}
