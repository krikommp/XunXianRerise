namespace Server;

// refresh_marker_navigation.py: mesh_line_points. Only reachability is needed for respawn.
internal static class MeshLine
{
    private const double Epsilon = 1e-8;
    private readonly record struct Interval(double Start, double End);

    internal static bool Reaches(DnmMesh mesh, int first, int last, NpcFreePosition origin, NpcFreePosition destination)
    {
        Interval? Clip(int index)
        {
            var face = mesh.Faces[index];
            double start = 0, end = 1;
            bool Edge(int left, int right)
            {
                var a = mesh.Vertices[left];
                var b = mesh.Vertices[right];
                double Side(NpcFreePosition p) => ((double)b.X-a.X)*(p.Z-a.Z) - ((double)b.Z-a.Z)*(p.X-a.X);
                double s = Side(origin), t = Side(destination);
                if (s > 0 && t > 0) return false;
                if (s > 0) start = Math.Max(start,s/(s-t));
                else if (t > 0) end = Math.Min(end,s/(s-t));
                return start <= end;
            }
            return Edge(face.A,face.B) && Edge(face.B,face.C) && Edge(face.C,face.A) ? new(start,end) : null;
        }

        if (Clip(first) is not {} initial || initial.Start > Epsilon) return false;
        var pending = new Stack<(int Face,Interval Range)>();
        var seen = new HashSet<int>{first};
        pending.Push((first,initial));
        while (pending.TryPop(out var current))
        {
            var (face,range) = current;
            if (face == last && range.End >= 1-Epsilon) return true;
            var (a,b,c) = mesh.Neighbors[face];
            foreach (int next in new[]{a,b,c})
            {
                if (next < 0 || seen.Contains(next)) continue;
                if (mesh.Doors.Any(d => d.First==face && d.Second==next || d.Second==face && d.First==next)) continue;
                if (Clip(next) is not {} adjacent || adjacent.End < range.End-Epsilon ||
                    Math.Max(range.Start,adjacent.Start) > Math.Min(range.End,adjacent.End)+Epsilon) continue;
                seen.Add(next);
                pending.Push((next,adjacent));
            }
        }
        return false;
    }
}
