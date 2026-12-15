using System.Text.Json;

namespace Server;

internal static class ResourceInspection
{
    internal const string Usage = "inspect catalog <root> | inspect field <root> <table> <key> <zero-based-column>";
    private static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);

    internal static int Run(string[] args, TextWriter output)
    {
        if (args is not (["catalog", _] or ["field", _, _, _, _])) throw new ArgumentException(Usage);
        int id = 0, key = 0, column = 0;
        if (args[0] == "field" && (!int.TryParse(args[2], out id) || !int.TryParse(args[3], out key) ||
            !int.TryParse(args[4], out column) || column < 0)) throw new ArgumentException(Usage);

        ResourceCatalog catalog;
        try { catalog = ResourceCatalog.Read(args[1]); }
        catch (Exception ex) when (ex is IOException or InvalidDataException or UnauthorizedAccessException)
        {
            output.WriteLine(JsonSerializer.Serialize(new { status = ResourceCatalog.Failure(ex),
                errorFile = Path.Combine(args[1], "index_list.txt"), detail = ex.Message }, Json));
            return 2;
        }
        if (args[0] == "catalog")
        {
            var rows = catalog.Rows.Select(r => new
            {
                r.Row, r.Id, r.Status, r.KeyColumn, r.FirstRecord, r.RawHex,
                members = r.Members.Select(file => new { file, status = catalog.MemberStatus(file) })
            });
            output.WriteLine(JsonSerializer.Serialize(new { catalog.FileName, rows }, Json));
            return 0;
        }
        var result = catalog.Lookup(id, key, column);
        output.WriteLine(JsonSerializer.Serialize(new { catalog.FileName, id, key, column, result.Status,
            result.Matches, result.ErrorFile, result.Detail }, Json));
        return result.Status is "ok" or "empty" ? 0 : 2;
    }
}
