namespace Server;

public static class RectangleTravel
{
    internal static bool Reaches(NpcFreeRectangle root, NpcFreeRectangle current, NpcFreePosition from, NpcFreePosition target, ulong destination)
    {
        NpcFreeRectangle? previous=null;
        for (int step=0;step<1000 && Walkable(current);step++)
        {
            if (current.X<=target.X && target.X<current.X+current.Width && current.Z<=target.Z && target.Z<current.Z+current.Width)
                return current.AreaId==destination;
            if (Exit(current,from,target,out var direction,out var hit)!=null) return false;
            var next=Neighbor(root,current,direction,hit,previous,null);
            if (next==null) return false;
            previous=current;
            current=next;
            from=new((float)hit.X,(float)hit.Z);
        }
        return false;
    }

    enum Direction { East, West, South, North }

    public static NpcMarker Move(NpcFreeNavigation nav, NpcMarker start, float distance, int draw,
        IReadOnlySet<ulong>? blocked = null)
    {
        if (distance <= 0 || start.Failure != null) return start;
        if (start.Mesh) return start with { Failure = "positive_distance_mesh_unverified" };
        var current = NpcFreePoint.FindRectangle(nav.Root, start.NavigationId);
        if (current == null) return start with { Failure = "rectangle_unresolved" };
        if (!Walkable(current)) return start with { Failure = "positive_distance_start_unverified" };

        // Follow the offline solver's float32 rounding points, including the angle conversion.
        int degrees = (draw % 360 + 360) % 360;
        float radians = degrees * (float)(Math.PI / 180);
        float dx = (float)Math.Sin(radians), dz = (float)-Math.Cos(radians);
        float norm = (float)double.Hypot(dx, dz);
        if (norm == 0) return start with { Failure = "positive_distance_invalid_direction" };
        float ux = dx / norm, uz = dz / norm;
        var last = start.Portal;
        var target = new NpcFreePosition((float)(last.X + ux * distance), (float)(last.Z + uz * distance));
        NpcFreeRectangle? previous = null;
        for (int step = 0; step < 1000; step++)
        {
            if (current.X <= target.X && target.X < current.X + current.Width &&
                current.Z <= target.Z && target.Z < current.Z + current.Width)
                return start with { NavigationId = current.AreaId, Portal = target };

            var failure = Exit(current, last, target, out var direction, out var hit);
            if (failure != null) return start with { Failure = failure };
            var next = Neighbor(nav.Root, current, direction, hit, previous, blocked);
            if (next == null)
            {
                float sx = (float)(hit.X - last.X), sz = (float)(hit.Z - last.Z);
                float length = (float)double.Hypot(sx, sz);
                var end = length > .1f ? new NpcFreePosition((float)(hit.X - ux * .1f), (float)(hit.Z - uz * .1f))
                    : length > 0 ? new NpcFreePosition((float)(last.X + sx * .5f), (float)(last.Z + sz * .5f))
                    : last;
                return start with { NavigationId = current.AreaId, Portal = end };
            }
            previous = current;
            current = next;
            last = new((float)hit.X, (float)hit.Z);
        }
        return start with { Failure = "positive_distance_step_limit_exceeded" };
    }

    static string? Exit(NpcFreeRectangle node, NpcFreePosition from, NpcFreePosition to,
        out Direction direction, out NpcFreePosition hit)
    {
        double dx = to.X - from.X, dz = to.Z - from.Z;
        double x = dx > 0 ? node.X + node.Width : node.X;
        double z = dz > 0 ? node.Z + node.Width : node.Z;
        double tx = dx == 0 ? double.PositiveInfinity : (x - from.X) / dx;
        double tz = dz == 0 ? double.PositiveInfinity : (z - from.Z) / dz;
        float iz = (float)(from.Z + tx * dz), ix = (float)(from.X + tz * dx);
        bool crossesX = tx is > 0 and <= 1 && node.Z <= iz && iz <= node.Z + node.Width;
        bool crossesZ = tz is > 0 and <= 1 && node.X <= ix && ix <= node.X + node.Width;
        direction = default;
        hit = default;
        if (!crossesX && !crossesZ) return "positive_distance_no_exit_edge";
        if (crossesX && crossesZ && Math.Abs(tx - tz) <= 1e-6) return "positive_distance_corner_unverified";
        if (crossesX && (!crossesZ || tx < tz))
        {
            direction = dx > 0 ? Direction.East : Direction.West;
            hit = new(x, iz);
        }
        else
        {
            direction = dz > 0 ? Direction.South : Direction.North;
            hit = new(ix, z);
        }
        return null;
    }

    static bool Walkable(NpcFreeRectangle node) => node.State == 1 && (node.AreaId & (1UL << 62)) == 0;

    static NpcFreeRectangle? Neighbor(NpcFreeRectangle root, NpcFreeRectangle current, Direction direction,
        NpcFreePosition hit, NpcFreeRectangle? previous, IReadOnlySet<ulong>? blocked)
    {
        ulong path = current.AreaId;
        int depth = (int)((path >> 54) & 127) - 1;
        if (depth is < 1 or > 27) return null;
        // Each quadrant encodes X in bit 0 and inverted Z in bit 1. Carry only along the travel axis.
        bool horizontal = direction is Direction.East or Direction.West;
        bool increment = direction is Direction.East or Direction.North;
        ulong mask = horizontal ? 1UL : 2UL;
        for (int i = 0; ; i++, mask <<= 2)
        {
            if (i == depth) return null;
            path ^= mask;
            if (((path & mask) != 0) == increment) break;
        }

        var node = root;
        for (int shift = 2 * (depth - 1); node.State == 3; shift -= 2)
        {
            // A finer neighbor needs the quadrant touching the intersection on its entry edge.
            double mid = node.Width / 2.0;
            int quadrant = shift >= 0 ? (int)((path >> shift) & 3) : direction switch
            {
                Direction.East => hit.Z < node.Z + mid ? 2 : 0,
                Direction.West => hit.Z < node.Z + mid ? 3 : 1,
                Direction.South => hit.X >= node.X + mid ? 3 : 2,
                _ => hit.X >= node.X + mid ? 1 : 0
            };
            long half = node.Width / 2;
            long x = node.X + half * (quadrant & 1);
            long z = node.Z + half * (1 - (quadrant >> 1));
            node = node.Children.FirstOrDefault(c => c.X == x && c.Z == z);
            if (node == null) return null;
        }
        if (ReferenceEquals(node, previous) || !Walkable(node) || blocked?.Contains(node.AreaId) == true) return null;
        double offset = horizontal ? hit.Z - node.Z : hit.X - node.X;
        return offset >= 0 && offset <= node.Width ? node : null;
    }
}
