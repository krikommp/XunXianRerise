using System.Globalization;
using System.Text.RegularExpressions;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.Text;

namespace XunXian.Gameplay.Social;

public sealed record InterlocutionRow(
    int Line1Based,
    int Type,
    string FilePath,
    string? StringParameterPath,
    string[] IntegerParametersRawColumns3To16);

public sealed record InterlocutionReferenceStatus(string Status, ResourceProvenance? Source = null);

public sealed record InterlocutionRejectedRow(int Line, string Reason);

public sealed class InterlocutionStartup
{
    public const string ConfigPath = "server/script_excel/interlocution/config.txt";

    public string Status { get; }
    public ResourceProvenance? Source { get; }
    public InterlocutionRow[] Rows { get; }
    public IReadOnlyDictionary<string, InterlocutionReferenceStatus>? References { get; }
    public InterlocutionRejectedRow[] RejectedRows { get; }

    private InterlocutionStartup(
        string status,
        ResourceProvenance? source,
        InterlocutionRow[] rows,
        IReadOnlyDictionary<string, InterlocutionReferenceStatus>? references,
        InterlocutionRejectedRow[] rejectedRows)
    {
        Status = status;
        Source = source;
        Rows = rows;
        References = references;
        RejectedRows = rejectedRows;
    }

    public static InterlocutionStartup Load(WorldResources resources, bool locateReferences = true)
    {
        ArgumentNullException.ThrowIfNull(resources);
        MountedResource member;
        try
        {
            member = resources.Read("mb", ConfigPath);
        }
        catch (FileNotFoundException)
        {
            return new InterlocutionStartup("missing", null, [], null, []);
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException)
        {
            return new InterlocutionStartup("read_error", null, [], null, []);
        }

        var source = member.Describe();
        TextTable table;
        try
        {
            table = TextResources.LoadTsv(member.Data, "gb18030");
        }
        catch (Exception ex) when (ex is InvalidDataException or System.Text.DecoderFallbackException)
        {
            return new InterlocutionStartup("invalid_config", source, [], null, []);
        }

        var rows = new List<InterlocutionRow>();
        var rejected = new List<InterlocutionRejectedRow>();

        for (int i = 1; i < table.Records.Length; i++)
        {
            var record = table.Records[i];
            var cells = record.Cells;
            try
            {
                if (cells.Length != 17 || string.IsNullOrEmpty(cells[1]))
                {
                    throw new FormatException("expected 17 columns and a file path");
                }
                int kind = TableReader.ParseInt(cells[0]);
                if (kind is < 0 or > 4)
                {
                    throw new FormatException("registration type outside 0-4");
                }
                for (int c = 3; c < cells.Length; c++)
                {
                    if (!string.IsNullOrEmpty(cells[c]))
                    {
                        _ = TableReader.ParseInt(cells[c]);
                    }
                }
                rows.Add(new InterlocutionRow(
                    record.FirstLine,
                    kind,
                    cells[1],
                    string.IsNullOrEmpty(cells[2]) ? null : cells[2],
                    cells[3..]));
            }
            catch (Exception ex) when (ex is FormatException or OverflowException)
            {
                rejected.Add(new InterlocutionRejectedRow(record.FirstLine, ex.Message));
            }
        }

        string status = rejected.Count > 0 ? "partial" : (rows.Count > 0 ? "loaded" : "empty");
        var startup = new InterlocutionStartup(status, source, rows.ToArray(), null, rejected.ToArray());
        return locateReferences ? startup.LocateReferences(resources) : startup;
    }

    public InterlocutionStartup LocateReferences(WorldResources resources)
    {
        var paths = new HashSet<string>(StringComparer.Ordinal);
        foreach (var row in Rows)
        {
            paths.Add(row.FilePath);
            if (row.StringParameterPath != null)
            {
                paths.Add(row.StringParameterPath);
            }
        }

        var refs = new Dictionary<string, InterlocutionReferenceStatus>(StringComparer.Ordinal);
        foreach (var path in paths)
        {
            refs[path] = ProbeReference(resources, path);
        }

        string status = refs.Values.Any(v => v.Status != "located") ? "partial" : Status;
        return new InterlocutionStartup(status, Source, Rows, refs, RejectedRows);
    }

    private static InterlocutionReferenceStatus ProbeReference(WorldResources resources, string path)
    {
        string normalized;
        try
        {
            normalized = TableReader.ResourcePath(path);
            if (!normalized.StartsWith("mb/", StringComparison.Ordinal))
            {
                return new InterlocutionReferenceStatus("invalid_reference");
            }
        }
        catch (ArgumentException)
        {
            return new InterlocutionReferenceStatus("invalid_reference");
        }

        try
        {
            var member = resources.Read("mb", normalized[3..]);
            return new InterlocutionReferenceStatus("located", member.Describe());
        }
        catch (FileNotFoundException)
        {
            return new InterlocutionReferenceStatus("missing");
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException)
        {
            return new InterlocutionReferenceStatus("read_error");
        }
    }
}

public sealed record InterlocutionMemberReport(
    string Role,
    string? Path,
    string Status,
    ResourceProvenance? Source = null,
    int? HeaderWidth = null,
    int? LogicalRecords = null,
    int? BlankRecords = null,
    int? ExpectedWidth = null,
    int? IntegerKeyRecords = null,
    int? DistinctIntegerKeys = null);

public static partial class InterlocutionInspector
{
    public const string LunarPath = "mb/server/script_excel/interlocution/lunar_calendar_map.txt";

    public static readonly IReadOnlyDictionary<string, int> RoleColumns =
        new Dictionary<string, int>(StringComparer.Ordinal)
        {
            ["dynamic_pool"] = 11,
            ["teaching_pool"] = 5,
            ["rookie_quest"] = 10,
            ["holiday_index"] = 3,
            ["holiday_leaf"] = 11,
            ["lunar_map"] = 4,
            ["holiday_info"] = 5,
        };

    private static readonly HashSet<string> KeyedRoles =
        new(StringComparer.Ordinal) { "dynamic_pool", "teaching_pool", "rookie_quest", "holiday_leaf", "lunar_map" };

    [GeneratedRegex(@"^([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})(?: +([0-9]{1,2}):([0-9]{1,2})(?::([0-9]{1,2}))?)?$", RegexOptions.CultureInvariant)]
    private static partial Regex SolarRegex();

    public static InterlocutionMemberReport InspectMember(WorldResources resources, string? path, string role)
    {
        if (!RoleColumns.TryGetValue(role, out int expectedWidth))
        {
            throw new ArgumentException($"unknown interlocution member role: '{role}'", nameof(role));
        }

        string? canonical = NormalizeMbPath(path);
        if (canonical == null)
        {
            return new InterlocutionMemberReport(role, null, string.IsNullOrEmpty(path) ? "path_not_configured" : "invalid_path");
        }

        MountedResource member;
        try
        {
            member = resources.Read("mb", canonical[3..]);
        }
        catch (FileNotFoundException)
        {
            return new InterlocutionMemberReport(role, canonical, "missing");
        }
        catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException)
        {
            return new InterlocutionMemberReport(role, canonical, "read_error");
        }

        var source = member.Describe();
        TextTable table;
        try
        {
            table = TextResources.LoadTsv(member.Data, "gb18030");
        }
        catch (Exception ex) when (ex is InvalidDataException or System.Text.DecoderFallbackException)
        {
            return new InterlocutionMemberReport(role, canonical, "invalid_tsv", source);
        }

        var records = table.Records.Skip(1).ToArray();
        int? headerWidth = table.Records.Length > 0 ? table.Records[0].Cells.Length : null;
        int blank = records.Count(r => !r.Cells.Any(c => c.Length > 0));
        int? intKeys = null;
        int? distinctKeys = null;
        if (KeyedRoles.Contains(role))
        {
            var keys = new List<int>();
            foreach (var r in records)
            {
                if (r.Cells.Length > 0 && TableReader.IsInteger(r.Cells[0]))
                {
                    try { keys.Add(TableReader.ParseInt(r.Cells[0])); } catch (OverflowException) { }
                }
            }
            intKeys = keys.Count;
            distinctKeys = keys.Distinct().Count();
        }

        return new InterlocutionMemberReport(
            role, canonical, "parsed", source, headerWidth, records.Length, blank, expectedWidth, intKeys, distinctKeys);
    }

    public static bool IsValidSolarDate(string text, int calendarYear)
    {
        var m = SolarRegex().Match(text);
        if (!m.Success) return false;
        int year = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
        int month = int.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture);
        int day = int.Parse(m.Groups[3].Value, CultureInfo.InvariantCulture);
        int hour = m.Groups[4].Success ? int.Parse(m.Groups[4].Value, CultureInfo.InvariantCulture) : 0;
        int minute = m.Groups[5].Success ? int.Parse(m.Groups[5].Value, CultureInfo.InvariantCulture) : 0;
        int second = m.Groups[6].Success ? int.Parse(m.Groups[6].Value, CultureInfo.InvariantCulture) : 0;
        try
        {
            _ = new DateTime(year, month, day, hour, minute, second);
            if (calendarYear != year)
            {
                _ = new DateTime(calendarYear, month, day);
            }
            return true;
        }
        catch (ArgumentOutOfRangeException)
        {
            return false;
        }
    }

    private static string? NormalizeMbPath(string? path)
    {
        if (string.IsNullOrEmpty(path)) return null;
        try
        {
            var normalized = TableReader.ResourcePath(path);
            return normalized.StartsWith("mb/", StringComparison.Ordinal) ? normalized : null;
        }
        catch (ArgumentException)
        {
            return null;
        }
    }
}
