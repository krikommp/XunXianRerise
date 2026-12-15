namespace Server;

static class RectangleTravelTests
{
    const ulong Root = (1UL << 63) | (1UL << 61) | (1UL << 54);
    const ulong Left = Root + (1UL << 54);
    const ulong Fine = Left + (1UL << 54) + 6;
    static readonly NpcFreeNavigation Nav = new(new(Root, 0, 0, 16, 3, [
        new(Left, 0, 8, 8, 1, []),
        new(Left + 1, 8, 8, 8, 3, [new(Fine, 8, 8, 4, 1, []), new(Fine + 1, 12, 8, 4, 1, [])]),
        new(Left + 2, 0, 0, 8, 1, [])
    ]), 4, (_, _) => throw new Exception());
    static readonly NpcMarker Start = new(Left, new(6, 10), PortalYaw: 123);

    [Test] static void crosses_finer_and_coarser_neighbors_in_both_directions()
    {
        var end = Start with { NavigationId = Fine + 1, Portal = new(14, 10) };
        Check.Equal(end, RectangleTravel.Move(Nav, Start, 8, 450));
        Check.Equal(Start, RectangleTravel.Move(Nav, end, 8, -90));
        var north = Start with { NavigationId = Left + 2, Portal = new(6, 6) };
        Check.Equal(north, RectangleTravel.Move(Nav, Start, 4, 0));
        Check.Equal(Start with { Portal = new(5.999999523162842, 10) }, RectangleTravel.Move(Nav, north, 4, 180));
    }

    [Test] static void oblique_travel_matches_python_float32_results()
    {
        var crossed = Start with { NavigationId = Fine, Portal = new(9.897480010986328, 10.89980411529541) };
        Check.Equal(crossed, RectangleTravel.Move(Nav, Start, 4, 103));
        var truncated = crossed with { Portal = new(11.902563095092773, 11.362713813781738) };
        Check.Equal(truncated, RectangleTravel.Move(Nav, Start, 8, 103, new HashSet<ulong> { Fine + 1 }));
    }

    [Test] static void targets_use_half_open_bounds()
    {
        Check.Equal(Start with { Portal = new(6, 8) }, RectangleTravel.Move(Nav, Start, 2, 0));
        Check.Equal(Start with { NavigationId = Fine, Portal = new(8, 10) }, RectangleTravel.Move(Nav, Start, 2, 90));
    }

    [Test] static void blocked_edges_truncate_in_last_reachable_rectangle()
    {
        var blocked = new HashSet<ulong> { Fine + 1 };
        Check.Equal(Start with { NavigationId = Fine, Portal = new(11.9f, 10) },
            RectangleTravel.Move(Nav, Start, 8, 90, blocked));
        var near = Start with { Portal = new(7.9375, 14) };
        Check.Equal(near with { Portal = new(7.96875, 14) }, RectangleTravel.Move(Nav, near, 1, 90));
        Check.Equal(Start with { Portal = new(.1f, 10) }, RectangleTravel.Move(Nav, Start, 10, 270));
    }

    [Test] static void failures_preserve_start_marker()
    {
        Check.Equal(Start with { Failure = "positive_distance_corner_unverified" }, RectangleTravel.Move(Nav, Start, 5, 45));
        var invalid = Start with { NavigationId = Left + 1 };
        Check.Equal(invalid with { Failure = "positive_distance_start_unverified" }, RectangleTravel.Move(Nav, invalid, 1, 0));
        var missing = Start with { NavigationId = 0 };
        Check.Equal(missing with { Failure = "rectangle_unresolved" }, RectangleTravel.Move(Nav, missing, 1, 0));
    }
}
