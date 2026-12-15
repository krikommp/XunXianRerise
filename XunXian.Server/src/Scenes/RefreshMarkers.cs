using System.Globalization;
using System.Xml.Linq;

namespace Server;

public sealed record RefreshMarker(string Alias, double X, double Y, double Z, string? Yaw);

public sealed class RefreshMarkers
{
    private readonly Dictionary<string,List<RefreshMarker?>> groups = [];

    public RefreshMarkers(string xml)
    {
        var root = XElement.Parse(xml);
        if (root.Name != "Root" || !root.Elements("Mark").Elements("Nodes").Any())
            throw new InvalidDataException("invalid_mark_layout");
        foreach (var node in root.Elements("Mark").Elements("Nodes").Elements("value"))
        {
            var alias = node.Element("Alias")?.Value ?? "";
            if (!groups.TryGetValue(alias, out var group)) groups.Add(alias,group = []);
            group.Add(Parse(alias,node.Element("Pos")?.Value,node.Element("Yaw")?.Value));
        }
    }

    private static RefreshMarker? Parse(string alias,string? pos,string? yaw)
    {
        if (pos is not ['{', .., '}']) return null;
        var fields = pos[1..^1].Split(',');
        if (fields.Length != 3) return null;
        Span<double> xyz = stackalloc double[3];
        for (int i = 0; i < 3; i++)
            if (!double.TryParse(fields[i],NumberStyles.Float,CultureInfo.InvariantCulture,out xyz[i]) || !double.IsFinite(xyz[i])) return null;
        return new(alias,xyz[0],xyz[1],xyz[2],yaw);
    }

    internal IReadOnlyList<RefreshMarker?> Group(string alias) => groups.TryGetValue(alias,out var values) ? values : [];
}
