using System.Globalization;
using System.Text.RegularExpressions;
using System.Xml.Linq;
using XunXian.Resources.Tables;

namespace XunXian.Resources.Navigation;

public sealed record MarkPoint3D(float X, float Y, float Z);

public sealed record MarkRegionPoint(
    int Index,
    string? Alias,
    string? Type,
    string? Parameter,
    string? RawPosition,
    MarkPoint3D? Position,
    string? Yaw,
    string? X,
    string? Y);

public sealed record MarkRegionRecord(
    int Index,
    string? Type,
    string? Alias,
    string? Parameter,
    int TypeCode,
    int? ParameterId,
    int? ParameterSecondary,
    int? AreaId,
    string? AreaRowPath,
    int? AreaRowLine,
    string Shape,
    int VertexCount,
    int UntaggedPointCount,
    int TaggedPointCount,
    MarkRegionPoint[] Points);

public sealed record MarkRegionCandidate(
    int Index,
    string? Type,
    int TypeCode,
    int? AreaId,
    string? AreaRowPath,
    int? AreaRowLine,
    int? ParameterId,
    int? ParameterSecondary,
    int[] Extent,
    string Decision,
    int? Intersections = null);

public sealed record MarkRegionQueryResult(
    float[] Query,
    int TypeCode,
    int[] Cell,
    string State,
    MarkRegionCandidate[] Candidates,
    MarkRegionCandidate? Winner,
    int[]? UnresolvedRecords = null,
    int? UnresolvedRecord = null);

public static partial class MarkRegionQueries
{
    public const int CellWidth = 16;

    public static readonly IReadOnlyDictionary<string, int> RegionTypes =
        new Dictionary<string, int>(StringComparer.Ordinal)
        {
            ["SCN"] = 0,
            ["SCRIPT"] = 2,
            ["SOUND"] = 3,
            ["FLY_LIMIT"] = 4,
            ["FLY_CANNOT"] = 5,
        };

    [GeneratedRegex(@"^\s*([+-]?[0-9]+)", RegexOptions.CultureInvariant)]
    private static partial Regex LeadingIntRegex();

    public static MarkPoint3D? ParsePoint(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
        {
            return null;
        }
        var parts = raw.Split(',');
        if (parts.Length != 3)
        {
            return null;
        }
        if (float.TryParse(parts[0].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out float x) &&
            float.TryParse(parts[1].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out float y) &&
            float.TryParse(parts[2].Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out float z) &&
            float.IsFinite(x) && float.IsFinite(y) && float.IsFinite(z))
        {
            return new MarkPoint3D(x, y, z);
        }
        return null;
    }

    public static MarkRegionRecord[] ParseMarkRegions(
        XElement markRoot,
        IReadOnlyDictionary<int, LoadedTableRow>? registeredAreas = null)
    {
        ArgumentNullException.ThrowIfNull(markRoot);
        var sections = markRoot.Elements("Mark").Elements("Regions").ToArray();
        if (markRoot.Name.LocalName != "Root" || sections.Length != 1)
        {
            throw new InvalidDataException("expected one Root/Mark/Regions section");
        }

        var records = new List<MarkRegionRecord>();
        int index = 0;
        foreach (var node in sections[0].Elements("value"))
        {
            string? kind = node.Element("Type")?.Value;
            string? parameter = node.Element("Param")?.Value;
            var parts = (parameter ?? "").Split('*', 3);
            int? parameterId = ParseParameterInt(parts[0]);
            int? secondary = parts.Length > 1 ? ParseParameterInt(parts[1]) : 0;
            int? areaId = kind == "SCN" ? parameterId : null;
            LoadedTableRow? areaRow = areaId.HasValue && registeredAreas != null
                ? registeredAreas.GetValueOrDefault(areaId.Value)
                : null;

            var points = new List<MarkRegionPoint>();
            int pointIndex = 0;
            var pointContainer = node.Element("Points");
            if (pointContainer != null)
            {
                foreach (var item in pointContainer.Elements("value"))
                {
                    string? rawPos = item.Element("Pos")?.Value;
                    points.Add(new MarkRegionPoint(
                        pointIndex++,
                        item.Element("Alias")?.Value,
                        item.Element("Type")?.Value,
                        item.Element("Param")?.Value,
                        rawPos,
                        ParsePoint(rawPos),
                        item.Element("Yaw")?.Value,
                        item.Element("X")?.Value,
                        item.Element("Y")?.Value));
                }
            }

            int untagged = points.Count(p => string.IsNullOrEmpty(p.Type));
            string shape = "polygon_candidate";
            if (points.Any(p => p.Position == null))
            {
                shape = "invalid_vertex_position";
            }
            else if (points.Count < 3)
            {
                shape = "insufficient_vertices";
            }

            records.Add(new MarkRegionRecord(
                index++,
                kind,
                node.Element("Alias")?.Value,
                parameter,
                kind != null && RegionTypes.TryGetValue(kind, out int code) ? code : -1,
                parameterId,
                secondary,
                areaId,
                areaRow?.Path,
                areaRow?.Line,
                shape,
                points.Count,
                untagged,
                points.Count - untagged,
                points.ToArray()));
        }

        return records.ToArray();
    }

    public static MarkRegionQueryResult QueryMarkRegion(
        IEnumerable<MarkRegionRecord> regions,
        float x,
        float y,
        float z,
        int typeCode)
    {
        ArgumentNullException.ThrowIfNull(regions);
        if (!ValidCoordinate(x) || !ValidCoordinate(y) || !ValidCoordinate(z))
        {
            throw new ArgumentOutOfRangeException(nameof(x), "region query coordinates must be finite signed 32-bit values");
        }

        int cellX = Cell(x);
        int cellZ = Cell(z);
        var geometries = new List<(MarkRegionRecord Region, (float X, float Z)[] Points, (float MinX, float MinZ, float MaxX, float MaxZ) Bounds)>();
        var unresolved = new List<int>();

        foreach (var region in regions)
        {
            if (region.Shape != "polygon_candidate")
            {
                unresolved.Add(region.Index);
                continue;
            }
            bool badVertex = false;
            var pts = new (float X, float Z)[region.Points.Length];
            for (int i = 0; i < region.Points.Length; i++)
            {
                var pos = region.Points[i].Position;
                if (pos == null || !ValidCoordinate(pos.X) || !ValidCoordinate(pos.Z))
                {
                    badVertex = true;
                    break;
                }
                pts[i] = (pos.X, pos.Z);
            }
            if (badVertex)
            {
                unresolved.Add(region.Index);
                continue;
            }
            geometries.Add((region, pts, Bounds(pts)));
        }

        if (unresolved.Count > 0)
        {
            return new MarkRegionQueryResult([x, y, z], typeCode, [cellX, cellZ], "unresolved_geometry", [], null,
                UnresolvedRecords: unresolved.ToArray());
        }
        if (geometries.Count == 0)
        {
            return new MarkRegionQueryResult([x, y, z], typeCode, [cellX, cellZ], "empty_atlas", [], null);
        }

        int lowX = geometries.Min(g => Cell(g.Bounds.MinX));
        int lowZ = geometries.Min(g => Cell(g.Bounds.MinZ));
        int highX = geometries.Max(g => Cell(g.Bounds.MaxX) + 1);
        int highZ = geometries.Max(g => Cell(g.Bounds.MaxZ) + 1);
        if (!(lowX * CellWidth <= x && x <= highX * CellWidth &&
              lowZ * CellWidth <= z && z <= highZ * CellWidth))
        {
            return new MarkRegionQueryResult([x, y, z], typeCode, [cellX, cellZ], "outside_atlas", [], null);
        }

        var matches = geometries
            .Where(g => Cell(g.Bounds.MinX) <= cellX && cellX <= Cell(g.Bounds.MaxX) + 1 &&
                        Cell(g.Bounds.MinZ) <= cellZ && cellZ <= Cell(g.Bounds.MaxZ) + 1)
            .ToArray();

        var candidates = new List<MarkRegionCandidate>(matches.Length);
        MarkRegionCandidate? winner = null;
        int truncatedY = (int)Math.Truncate(y);

        foreach (var (region, pts, bounds) in matches)
        {
            int[] extent = [(int)Math.Truncate(bounds.MaxX) - (int)Math.Truncate(bounds.MinX),
                            (int)Math.Truncate(bounds.MaxZ) - (int)Math.Truncate(bounds.MinZ)];

            if (region.TypeCode != typeCode)
            {
                candidates.Add(CreateCandidate(region, extent, "type_mismatch"));
                continue;
            }
            if (matches.Length == 1)
            {
                var c = CreateCandidate(region, extent, "single_record_type_match");
                candidates.Add(c);
                winner = c;
                continue;
            }

            int crossings = Intersections(pts, x, z);
            if (crossings % 2 == 0)
            {
                candidates.Add(CreateCandidate(region, extent, "outside_polygon", crossings));
                continue;
            }
            if (region.ParameterSecondary is not int secondary)
            {
                candidates.Add(CreateCandidate(region, extent, "unresolved_parameter", crossings));
                return new MarkRegionQueryResult([x, y, z], typeCode, [cellX, cellZ], "unresolved_parameter",
                    candidates.ToArray(), null, UnresolvedRecord: region.Index);
            }

            string decision;
            if (winner == null)
            {
                decision = "first_polygon_match";
                var c = CreateCandidate(region, extent, decision, crossings);
                candidates.Add(c);
                winner = c;
                continue;
            }

            int selected = winner.ParameterSecondary!.Value;
            if (secondary < truncatedY && (secondary > selected || truncatedY < selected))
            {
                decision = "selected_by_height_parameter";
                var c = CreateCandidate(region, extent, decision, crossings);
                candidates.Add(c);
                winner = c;
            }
            else if (secondary == selected && extent[0] < winner.Extent[0] && extent[1] < winner.Extent[1])
            {
                decision = "selected_by_smaller_extent";
                var c = CreateCandidate(region, extent, decision, crossings);
                candidates.Add(c);
                winner = c;
            }
            else
            {
                decision = "retained_previous_match";
                candidates.Add(CreateCandidate(region, extent, decision, crossings));
            }
        }

        string state = winner != null ? "matched" : (matches.Length > 0 ? "no_match" : "empty_cell");
        return new MarkRegionQueryResult([x, y, z], typeCode, [cellX, cellZ], state, candidates.ToArray(), winner);
    }

    public static bool ContainsXz(IReadOnlyList<MarkPoint3D> vertices, float x, float z)
    {
        bool inside = false;
        for (int i = 0; i < vertices.Count; i++)
        {
            var left = vertices[i];
            var right = vertices[(i + 1) % vertices.Count];
            double ax = left.X, az = left.Z;
            double bx = right.X, bz = right.Z;
            double cross = (x - ax) * (bz - az) - (z - az) * (bx - ax);
            if (cross == 0 && Math.Min(ax, bx) <= x && x <= Math.Max(ax, bx) &&
                Math.Min(az, bz) <= z && z <= Math.Max(az, bz))
            {
                throw new ArgumentException("coordinates must be away from polygon edges");
            }
            if ((az > z) != (bz > z) && x < ax + (bx - ax) * (z - az) / (bz - az))
            {
                inside = !inside;
            }
        }
        return inside;
    }

    private static MarkRegionCandidate CreateCandidate(MarkRegionRecord region, int[] extent, string decision, int? intersections = null) =>
        new(region.Index, region.Type, region.TypeCode, region.AreaId, region.AreaRowPath, region.AreaRowLine,
            region.ParameterId, region.ParameterSecondary, extent, decision, intersections);

    private static int? ParseParameterInt(string text)
    {
        var m = LeadingIntRegex().Match(text);
        if (!m.Success) return 0;
        try { return TableReader.ParseInt(m.Groups[1].Value); }
        catch (OverflowException) { return null; }
    }

    private static bool ValidCoordinate(float value) =>
        float.IsFinite(value) && value >= int.MinValue && value < (double)(1L << 31);

    private static int Cell(float value) => (int)Math.Truncate(Math.Truncate(value) / CellWidth);

    private static (float MinX, float MinZ, float MaxX, float MaxZ) Bounds((float X, float Z)[] points)
    {
        float minX = points[0].X, maxX = points[0].X;
        float minZ = points[0].Z, maxZ = points[0].Z;
        for (int i = 1; i < points.Length; i++)
        {
            if (points[i].X < minX) minX = points[i].X;
            if (points[i].X > maxX) maxX = points[i].X;
            if (points[i].Z < minZ) minZ = points[i].Z;
            if (points[i].Z > maxZ) maxZ = points[i].Z;
        }
        return (minX, minZ, maxX, maxZ);
    }

    private static int Intersections((float X, float Z)[] points, float x, float z)
    {
        double rayX = 8000.0 - x;
        double rayZ = -z;
        int crossings = 0;
        for (int i = 0; i < points.Length; i++)
        {
            var (ax, az) = points[i];
            var (bx, bz) = points[(i + 1) % points.Length];
            double edgeX = bx - ax;
            double edgeZ = bz - az;
            double determinant = rayX * edgeZ - rayZ * edgeX;
            if (determinant == 0) continue;
            double dx = ax - x;
            double dz = az - z;
            double t = (dx * edgeZ - dz * edgeX) / determinant;
            double u = (dx * rayZ - dz * rayX) / determinant;
            if (t is >= 0 and <= 1 && u is >= 0 and <= 1)
            {
                crossings++;
            }
        }
        return crossings;
    }
}
