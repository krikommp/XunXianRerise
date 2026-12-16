using System.Text;
namespace Server;

public sealed record AreaRefreshEntry(int Line,int? Key,NpcRowResult Result);
public sealed record AreaRefreshBatch(string Status,IReadOnlyList<AreaRefreshEntry> Entries);

public static class AreaRefreshTable
{
    public static NpcRowResult Resolve(ResourceCatalog catalog, int area, int refreshId, RefreshMarkers markers,
        Func<RefreshMarker,bool,NpcMarker?> resolve, bool withDirections = false, bool still = false)
    {
        var rows = new List<(int Line,string[] Cells)>();
        var status = Scan(catalog,area,(line,key,cells)=>{ if (key==refreshId) rows.Add((line,cells)); },still);
        if (status!="ok") return new(status);
        return rows.Count switch
        {
            0 => new("missing_refresh_id"),
            1 => NpcRowParser.Parse(rows[0].Line,rows[0].Cells,markers,resolve,withDirections,still),
            _ => new("ambiguous_refresh_id")
        };
    }

    public static AreaRefreshBatch ReadAll(ResourceCatalog catalog,int area,RefreshMarkers markers,
        Func<RefreshMarker,bool,NpcMarker?> resolve,bool withDirections=false,bool still=false)
    {
        List<AreaRefreshEntry> entries=[];
        var status=Scan(catalog,area,(line,key,cells)=>entries.Add(new(line,key,key==null
            ? new("unverified_refresh_key") : NpcRowParser.Parse(line,cells,markers,resolve,withDirections,still))),still);
        return new(status,entries);
    }

    internal static (string Status, string? Member) Source(ResourceCatalog catalog, int area, bool still = false)
    {
        var field = catalog.Lookup(121,area,2);
        if (field.Status != "ok") return ("area_" + field.Status, null);
        if (field.Text is not string text || !Ascii.IsValid(text)) return ("unsupported_area_name", null);
        var name = text.Trim();
        if (name.Length == 0 || name.IndexOfAny(['/', '\\', ':', '\0']) >= 0) return ("invalid_area_name", null);
        var folder = still ? "still_refresh" : "area_refresh";
        var member = $"server/{folder}/{name}.txt";
        return (catalog.MemberStatus(member), member);
    }

    private static string Scan(ResourceCatalog catalog,int area,Action<int,int?,string[]> visit,bool still=false)
    {
        var (status, member) = Source(catalog, area, still);
        if (status != "ok" || member == null) return status;
        var data = catalog.ReadMember(member);
        KeyIndex.Scan(data,0,1,null,null,readRow:visit);
        return "ok";
    }
}
