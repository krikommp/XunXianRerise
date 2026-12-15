namespace Server;

static class NpcFreePointTests
{
    const ulong RootId = (1UL << 61) | (1UL << 54);
    static readonly NpcFreeNavigation Navigation = new(new(RootId, 0, 0, 16, 1, []), 4, (x, z) => 2 * x + z);
    static readonly NpcFreeAttempt Attempt = new("rectangle_bound", "found", RootId, new(5.5, 6.125));

    [Test]
    static void SearchVisitsFourRingsInPythonEdgeOrder()
    {
        var cells = NpcFreePoint.SearchCells(5, 6).ToArray();
        Check.Equal(81, cells.Length);
        Check.Equal(81, cells.Distinct().Count());
        Check.Equal(new NpcFreeCell(5, 6), cells[0]);
        for (int r = 1; r <= 4; r++)
        {
            int start = (2 * r - 1) * (2 * r - 1);
            for (int i = 0; i < 8 * r; i++)
            {
                int side = i % 2 == 0 ? -r : r;
                var expected = i / 2 <= 2 * r
                    ? new NpcFreeCell(5 - r + i / 2, 6 + side)
                    : new NpcFreeCell(5 + side, 6 - 3 * r + i / 2);
                Check.Equal(expected, cells[start + i], $"radius {r}, index {i}");
            }
        }
    }

    [Test]
    static void EmptyOriginPreservesPortalAndSkipsLineCheck()
    {
        var result = NpcFreePoint.Replay(Navigation, Attempt, new() { LineRejections = [new(5, 6)] });
        Check.Equal("found", result.Status);
        Check.Equal(new NpcFreeCheck(new(5, 6), 0, "original_point"), result.CheckedCells!.Single());
        Check.True(result.AddedMarks is [] && result.Registration is null);
        Check.Equal<NpcFreePosition?>(Attempt.Portal, result.Xz);
        Check.Equal<NpcFreeCell?>(new NpcFreeCell(5, 6), result.SpaceCell);
        Check.Equal<ulong?>(RootId, result.NavigationId);
        Check.Equal<double?>(17.125, result.TerrainY);
    }

    [Test]
    static void CountsSelectQuarterOffsetsAndOnlyNewRejectionsAreSorted()
    {
        var occupancy = new NpcFreeOccupancy
        {
            Counts = [(new(5, 6), 1), (new(4, 5), 2), (new(4, 7), 3), (new(5, 5), 4)],
            Marked = [new(5, 7)],
            LineRejections = [new(5, 6), new(4, 5), new(4, 7), new(5, 5), new(5, 7)]
        };
        var result = NpcFreePoint.Replay(Navigation, Attempt, occupancy);
        NpcFreeCheck[] expected =
        [
            new(new(5, 6), 1, "line_rejected", new NpcFreePosition(5.75, 6.25)),
            new(new(4, 5), 2, "line_rejected", new NpcFreePosition(4.75, 5.75)),
            new(new(4, 7), 3, "line_rejected", new NpcFreePosition(4.25, 7.75)),
            new(new(5, 5), 4, "filtered"),
            new(new(5, 7), 0, "filtered"),
            new(new(6, 5), 0, "same_rectangle_line", new NpcFreePosition(6.25, 5.25))
        ];
        Check.True(expected.SequenceEqual(result.CheckedCells!));
        Check.True(result.AddedMarks!.SequenceEqual(new NpcFreeCell[] { new(4, 5), new(4, 7), new(5, 6) }));
        Check.True(occupancy.Marked is [{ X: 5, Z: 7 }]);
        Check.Equal("found", result.Status);
        Check.Equal(expected[^1].TargetXz, result.Xz);
        Check.Equal<NpcFreeCell?>(new NpcFreeCell(6, 5), result.SpaceCell);
        Check.Equal<double?>(17.75, result.TerrainY);
    }

    [Test]
    static void UnprovenLineStopsBeforeHeightAndRegistration()
    {
        var root = Navigation.Root;
        foreach (var node in new[] { root with { State = 2 }, root with { AreaId = RootId | (1UL << 62) },
                     root with { X = 5 }, root with { Z = 6 } })
        {
            var nav = Navigation with { Root = node, Height = (_, _) => throw new Exception("Unexpected height lookup") };
            var attempt = Attempt with { NavigationId = node.AreaId };
            var result = NpcFreePoint.Replay(nav, attempt, new()
            {
                Counts = [(new(5, 6), 1)], LineRejections = [new(5, 6)]
            }, 42, true);
            Check.Equal("line_result_required", result.Status);
            Check.True(result.AddedMarks is [{ X: 5, Z: 6 }]);
            Check.Equal(2, result.CheckedCells!.Count);
            Check.Equal(new NpcFreeCheck(new(4, 5), 0, "line_result_required", new NpcFreePosition(4.25, 5.25)),
                result.CheckedCells[1]);
            Check.True(result.Xz is null && result.NavigationId is null && result.SpaceCell is null &&
                result.TerrainY is null && result.Registration is null);
        }
    }

    [Test]
    static void PortalOnRectangleBoundaryRequiresLineResult()
    {
        var nav = Navigation with { Root = Navigation.Root with { X = 5 } };
        var result = NpcFreePoint.Replay(nav, Attempt with { Portal = new(5, 6.5) },
            new() { Counts = [(new(5, 6), 1)] });
        Check.Equal("line_result_required", result.Status);
        Check.True(result.AddedMarks is []);
    }

    [Test]
    static void ExhaustionFiltersOutsideSpaceAndFinishesAtTruncatedPortalCell()
    {
        var attempt = Attempt with { Portal = new(-.5, .75) };
        var result = NpcFreePoint.Replay(Navigation with { Depth = 0 }, attempt,
            new() { Marked = [new(0, 0)] }, 0, true);
        Check.Equal("exhausted", result.Status);
        Check.Equal(81, result.CheckedCells!.Count);
        Check.True(result.CheckedCells.All(c => c.Status == "filtered" && c.TargetXz is null));
        Check.True(result.AddedMarks is []);
        Check.Equal<NpcFreePosition?>(attempt.Portal, result.Xz);
        Check.Equal<NpcFreeCell?>(new NpcFreeCell(0, 0), result.SpaceCell);
        Check.Equal<double?>(-.25, result.TerrainY);
        Check.Equal(new NpcFreeRegistration("dummy_id_saved", 2, DummyId: 0), result.Registration);
    }

    [Test]
    static void NavigationAndTemplateFailuresReturnOnlyStatusInPriorityOrder()
    {
        var missing = Attempt with { TemplateStatus = "missing" };
        var unresolved = new NpcFreeResult("unresolved_start_navigation");
        Check.Equal(unresolved, NpcFreePoint.Replay(null, missing, new()));
        Check.Equal(unresolved, NpcFreePoint.Replay(Navigation, missing with { MarkerStatus = "unknown" }, new()));
        Check.Equal(new NpcFreeResult("unresolved_template"),
            NpcFreePoint.Replay(Navigation, missing with { NavigationId = 0 }, new()));
        foreach (ulong id in new[] { 1UL << 54, 1UL << 61, RootId + 1, RootId + (1UL << 54) })
            Check.Equal(unresolved, NpcFreePoint.Replay(Navigation, Attempt with { NavigationId = id }, new()));
        foreach (int depth in new[] { -1, 32 })
            Check.Equal(new NpcFreeResult("unresolved_space_extent"),
                NpcFreePoint.Replay(Navigation with { Depth = depth }, Attempt, new()));
    }

    [Test]
    static void EncodedChildUsesInvertedZAndRequiresExactAreaId()
    {
        const ulong id = (1UL << 61) | (2UL << 54) | 2UL;
        var leaf = new NpcFreeRectangle(id, 0, 0, 8, 1, []);
        var nav = Navigation with { Depth = 31, Root = Navigation.Root with { State = 2, Children = [leaf] } };
        var attempt = Attempt with { NavigationId = id };
        var result = NpcFreePoint.Replay(nav, attempt, new() { Counts = [(new(5, 6), 3)] });
        Check.Equal("same_rectangle_line", result.CheckedCells!.Single().Status);
        Check.Equal<ulong?>(id, result.NavigationId);
        Check.Equal(new NpcFreeResult("unresolved_start_navigation"),
            NpcFreePoint.Replay(nav, attempt with { NavigationId = id | (1UL << 63) }, new()));
    }

    [Test]
    static void InvalidInputsFailBeforeNavigationLookup()
    {
        static void Invalid(NpcFreeOccupancy occupancy, int? dummy = null)
        {
            try { NpcFreePoint.Replay(null, Attempt, occupancy, dummy); }
            catch (ArgumentException) { return; }
            throw new Exception("Expected invalid replay input to be rejected");
        }
        Invalid(new() { Counts = [(new(1, 2), -1)] });
        Invalid(new() { Counts = [(new(1, 2), 0), (new(1, 2), 1)] });
        Invalid(new(), 0);
    }

    [Test]
    static void TypeTwoRequiresExactTemplateAndSingleMemberDigests()
    {
        const string first = "e5ff732cae2b2cc4a1c83bfd13a9a3d646ab1f8f08b83deae81f10d08620e218";
        const string second = "d5a12bb3c1ac54bb690671fc08d3b9932b4f7c0d19685020708799a38631b43a";
        var tables = new Dictionary<int, string[]> { [82] = [first], [83] = [second] };
        Check.True(NpcFreePoint.HasVerifiedTypeTwoRegistration(6110, tables));
        Check.True(!NpcFreePoint.HasVerifiedTypeTwoRegistration(6111, tables));
        foreach (int key in new[] { 82, 83 })
        {
            var original = tables[key];
            tables.Remove(key);
            Check.True(!NpcFreePoint.HasVerifiedTypeTwoRegistration(6110, tables));
            tables[key] = [original[0], original[0]];
            Check.True(!NpcFreePoint.HasVerifiedTypeTwoRegistration(6110, tables));
            tables[key] = [original[0].ToUpperInvariant()];
            Check.True(!NpcFreePoint.HasVerifiedTypeTwoRegistration(6110, tables));
            tables[key] = original;
        }
    }

    [Test]
    static void DummyRegistrationDependsOnBuildResultAndTerrain()
    {
        static NpcFreeRegistration? Register(int? value) =>
            NpcFreePoint.Replay(Navigation, Attempt, new(), value, true).Registration;
        Check.Equal(new NpcFreeRegistration("dummy_result_required", 2), Register(null));
        Check.Equal(new NpcFreeRegistration("dummy_failed", 2, BuildResult: -7), Register(-1));
        Check.Equal(new NpcFreeRegistration("dummy_id_saved", 2, DummyId: 42), Register(42));
        foreach (var error in new Exception[] { new KeyNotFoundException(), new IndexOutOfRangeException(),
                     new ArgumentException(), new InvalidDataException() })
        {
            var result = NpcFreePoint.Replay(Navigation with { Height = (_, _) => throw error }, Attempt, new(), 42, true);
            Check.Equal("found", result.Status);
            Check.Equal<NpcFreePosition?>(Attempt.Portal, result.Xz);
            Check.True(result.TerrainY is null);
            Check.Equal(new NpcFreeRegistration("terrain_height_unavailable"), result.Registration);
        }
    }
}
