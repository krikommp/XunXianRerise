using System.Globalization;
namespace Server;

public sealed record NpcRowResult(string Status, NpcRefreshRow? Row = null);

public static class NpcRowParser
{
    public static NpcRowResult Parse(int line, IReadOnlyList<string> cells, RefreshMarkers markers,
        Func<RefreshMarker,bool,NpcMarker?> resolve, bool withDirections = false, bool still = false)
    {
        string Field(int i) => i < cells.Count ? cells[i] : "";
        int? Number(int i) => Field(i) == "" ? 0 : KeyIndex.Decimal(Field(i));
        if (Field(11) != "" || Field(12) != "" || Field(13) != "") return new("time_or_weather_branch");
        if (!still && Field(1).Length > 64) return new("npc_alias_exceeds_limit");
        if (!still && Field(1).Any(c=>c>127)) return new("npc_alias_byte_length_unresolved");
        if (Number(6) is not int count || Number(8) is not int random || (still ? 0 : Number(39)) is not int literal ||
            (still ? 0 : Number(40)) is not int calendar || !double.TryParse(Field(9)=="" ? "0" : Field(9),NumberStyles.Float,
            CultureInfo.InvariantCulture,out var distance) || !double.IsFinite(distance)) return new("invalid_dispatch_field");
        if (count <= 0) return new("nonpositive_count");
        if (cells.Count <= 7) return new("missing_marker_column");
        var points = markers.Group(Field(7));
        if (points.Count == 0 && random != 1) return new("no_matching_markers");
        if (calendar > 0) return new("calendar_seeded_candidates");
        if (distance > float.MaxValue) return new("invalid_dispatch_field");
        if (distance > 0 && !withDirections) return new("direction_resolution_required");
        List<int> templates = [];
        if (Field(2) != "") foreach (var token in Field(2).Split('*'))
        {
            if (KeyIndex.Decimal(token) is not int id) return new("unverified_candidate_vector");
            templates.Add(id);
        }
        var resolved = points.Select(p=>p == null ? null : resolve(p,literal != 0)).ToArray();
        string minimum=Field(3).Trim();
        int seconds = !still && minimum.Length>0 && minimum==Field(4).Trim() &&
            minimum.All(char.IsAsciiDigit) && string.IsNullOrWhiteSpace(Field(5))
            ? KeyIndex.Decimal(minimum) ?? throw new InvalidDataException("respawn interval overflow") : 0;
        return new("dispatch_inputs",new(line,count,random == 1,templates.ToArray(),resolved,(float)distance,seconds));
    }
}
