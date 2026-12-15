using System.Text.RegularExpressions;

namespace Server;

// For rectangle-only scenes or points already confirmed to have no mesh hits.
public sealed class RectangleMarkerResolver(NpcFreeNavigation navigation)
{
    public NpcFreeRectangle? AreaOf(double x, double z)
    {
        if (!double.IsFinite(x) || !double.IsFinite(z)) throw new ArgumentException("nonfinite DRT point");
        if (x < 0 || z < 0 || x >= 4096 || z >= 4096) return null;
        var node = navigation.Root;
        while (node.State == 3)
        {
            NpcFreeRectangle? match = null;
            foreach (var child in node.Children)
            {
                if (x < child.X || x > child.X + child.Width || z < child.Z || z > child.Z + child.Width) continue;
                if (match != null) return null;
                match = child;
            }
            if (match == null) return null;
            node = match;
        }
        return node;
    }

    internal static int? Yaw(RefreshMarker marker)
    {
        var token = Regex.Match(marker.Yaw ?? "", @"^\s*([+-]?[0-9]+)");
        return KeyIndex.Decimal(token.Groups[1].Value) is int yaw && yaw <= int.MaxValue - 180
            ? ((yaw + 180) % 360 + 360) % 360 : null;
    }

    public NpcMarker? Resolve(RefreshMarker marker, bool literal)
    {
        if (literal) return null;
        float x = (float)marker.X, z = (float)marker.Z;
        if (!float.IsFinite(x) || !float.IsFinite((float)marker.Y) || !float.IsFinite(z)) return null;
        if (Yaw(marker) is not int yaw) return null;
        var node = AreaOf(x,z);
        if (node == null || !ReferenceEquals(NpcFreePoint.FindRectangle(navigation.Root,node.AreaId),node)) return null;
        return new NpcMarker(node.AreaId,new(x,z)) { PortalYaw = yaw };
    }
}
