using System.Text;

namespace Server;

public sealed record PreloadField(string Name, int Table, int Key, int Column, string? Expected,
    string? Value, string Status, FieldResult Evidence);
public sealed record PreloadDecision(string Service, PreloadHost Host, string Route, string Reason);
public sealed record PreloadReport(int SceneId, int? SceneType, int? RequiredHostType, int? Fee,
    List<PreloadField> Fields, string[] DependencyGaps, PreloadDecision[] Configurations,
    string ResourceLoad, string InstanceCreated);

public static class Preload71
{
    internal static bool InputError(Exception error) => error is IOException or InvalidDataException
        or UnauthorizedAccessException or ArgumentException or NotSupportedException;

    public static PreloadReport Inspect(string tableRoot, string shmRoot)
    {
        ResourceCatalog? catalog = null;
        FieldResult? failure = null;
        try { catalog = ResourceCatalog.Read(tableRoot); }
        catch (Exception e) when (InputError(e))
        {
            failure = new(ResourceCatalog.Failure(e), [], "index_list.txt");
        }

        var fields = new List<PreloadField>();
        int? Read(string name, int table, int key, int column, string? expected = null, bool numeric = false)
        {
            var result = catalog?.Lookup(table, key, column) ?? failure!;
            string status = result.Status;
            string? value = null;
            int? number = null;
            if (status == "ok")
            {
                value = result.Text;
                if (value == null) status = "invalid_encoding";
                else if (numeric && (number = result.Integer) == null) status = "invalid_integer";
                else if (expected != null && value != expected) status = "binding_mismatch";
            }
            fields.Add(new(name, table, key, column, expected, value, status, result));
            return number;
        }

        Read("mapDirectory", 123, 71, 0);
        int? type = Read("sceneType", 123, 71, 3, numeric: true);
        Read("sceneScript", 123, 71, 31, "washi");
        int? required = Read("requiredHostType", 123, 71, 37, numeric: true);
        Read("scriptRegistration", 149, 79, 2, "c_washi");
        Read("Scn_Init", 149, 79, 28, "1");
        Read("Scn_PlayerIn", 149, 79, 29, "1");
        int? fee = Read("fee", WorldDefines.Table, WorldDefines.WashiFeeKey, WorldDefines.ValueColumn, numeric: true);

        // Each entry has its own preprocessor state. Only the startup candidate and host gate decide routing.
        PreloadDecision Decide(string service, string entry)
        {
            PreloadHost host;
            try { host = new PreloadConfig(Path.GetFullPath(shmRoot)).Read(entry); }
            catch (Exception e) when (InputError(e))
            {
                host = new(entry, [], [], ResourceCatalog.Failure(e), null, null, "unknown", entry, 0);
            }
            if (type == null) return new(service, host, "unknown", "scene_type_unresolved");
            if (type is not (1 or 33)) return new(service, host, "not_preload_candidate", "scene_type_excluded");
            if (required == null) return new(service, host, "unknown", "required_host_type_unresolved");
            if (host.Status != "known") return new(service, host, "unknown", host.Status);
            return required == host.Value
                ? new(service, host, "eligible_for_construction", "host_type_matches")
                : new(service, host, "skipped_host_type", "host_type_differs");
        }

        return new(71, type, required, fee, fields, fields.Where(f => f.Status != "ok").Select(f => f.Name).ToArray(),
            [Decide("world", "TTYGZS/debugS/gzs_cfg1.txt"), Decide("trade", "TTYGZS/debugS/gzs_cfg9.txt")],
            "unknown", "unknown");
    }
}
