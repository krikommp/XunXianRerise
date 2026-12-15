using System.Formats.Tar;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using XunXian.Resources.World;

namespace XunXian.Runtime.ControlPlane;

public sealed record IniOptionStatus(string Kind, string Status, int? Line = null, object? Value = null);

public sealed record BackendIniReport(
    string Source,
    int SizeBytes,
    string Sha256,
    IReadOnlyDictionary<string, IniOptionStatus> DeclaredOptions);

public sealed record OrgUnitMember(string Name, int Offset);

public sealed record OrgField(
    int Id,
    string Name,
    string Kind,
    int? Width,
    int? Capacity = null,
    string? Unit = null,
    int? UnitSize = null,
    int? KeyWidth = null,
    int? KeyOffset = null,
    OrgUnitMember[]? UnitMembers = null);

public sealed record OrgSchema(
    string Source,
    int SizeBytes,
    string Sha256,
    IReadOnlyDictionary<int, OrgField> Fields)
{
    public OrgField Field(int number) =>
        Fields.TryGetValue(number, out var f)
            ? f
            : throw new KeyNotFoundException($"unknown organization field {number}");
}

public sealed record GatewayConfigSummary(
    string Entry,
    string[] Files,
    ConfigValue[] Includes,
    ConfigValue[] Plugins,
    ConfigValue? CfgExt,
    string? ExplicitResourceRoot);

public sealed record ServiceStaticInputsReport(
    WorldConfigurationSummary? Gms,
    GatewayConfigSummary? Gateway,
    BackendIniReport? Backend,
    OrgSchema? Org);

public static partial class ServiceStaticInputs
{
    public const string GatewayEntry = "runtime/xx/shm/XCLS2/cls2_cfg1.txt";
    public const string IniMember = StartupConfigParser.PayloadPrefix + "runtime/all/xxsrv.ini";
    public const string OrgMember = StartupConfigParser.PayloadPrefix + "bin/org-schema.json";

    private static readonly IReadOnlyDictionary<(string Section, string Key), string> IniAllowlist =
        new Dictionary<(string, string), string>
        {
            [("localsrv", "enabled")] = "boolean",
            [("dbi", "enabled")] = "boolean",
            [("dbi", "nodb")] = "boolean",
            [("stubs", "enabled")] = "boolean",
            [("stubs", "glogger_count")] = "integer",
        };

    private static readonly HashSet<string> TrueValues = new(StringComparer.OrdinalIgnoreCase)
        { "1", "y", "on", "yes", "true" };
    private static readonly HashSet<string> FalseValues = new(StringComparer.OrdinalIgnoreCase)
        { "0", "n", "no", "off", "false" };

    [GeneratedRegex(@"^[+-]?[0-9]+$", RegexOptions.CultureInvariant)]
    private static partial Regex SignedInt64Regex();

    public static BackendIniReport LoadBackendIni(string sourcePath)
    {
        var full = Path.GetFullPath(sourcePath);
        byte[] raw;
        string origin;
        if (full.EndsWith(".ini", StringComparison.OrdinalIgnoreCase))
        {
            raw = File.ReadAllBytes(full);
            origin = full;
        }
        else if (Directory.Exists(full))
        {
            var memberPath = ConfineUnder(full, IniMember[StartupConfigParser.PayloadPrefix.Length..]);
            raw = File.ReadAllBytes(memberPath);
            origin = memberPath;
        }
        else
        {
            raw = ReadTarMember(full, IniMember);
            origin = $"{full}!/{IniMember}";
        }

        return new BackendIniReport(
            origin,
            raw.Length,
            Convert.ToHexStringLower(SHA256.HashData(raw)),
            InspectIni(raw));
    }

    public static IReadOnlyDictionary<string, IniOptionStatus> InspectIni(byte[] raw)
    {
        var selected = new Dictionary<(string Section, string Key), (int Line, string? Value)>();
        string section = "";
        var text = new UTF8Encoding(false, false).GetString(raw);
        var lines = text.Split('\n');

        for (int idx = 0; idx < lines.Length; idx++)
        {
            int lineNo = idx + 1;
            string line = lines[idx].Trim();
            if (line.Length == 0 || line[0] is '#' or ';')
            {
                continue;
            }
            if (line.StartsWith('[') && line.EndsWith(']'))
            {
                section = line[1..^1].Trim().ToLowerInvariant();
                continue;
            }
            int eq = line.IndexOf('=');
            if (eq < 0)
            {
                throw new InvalidDataException($"line {lineNo}: expected assignment");
            }
            string key = line[..eq].Trim().ToLowerInvariant();
            if (IniAllowlist.ContainsKey((section, key)))
            {
                selected[(section, key)] = (lineNo, line[(eq + 1)..].Trim());
            }
        }

        var result = new Dictionary<string, IniOptionStatus>(StringComparer.Ordinal);
        foreach (var ((sec, key), kind) in IniAllowlist)
        {
            string name = $"{sec}.{key}";
            if (!selected.TryGetValue((sec, key), out var found))
            {
                result[name] = new IniOptionStatus(kind, "absent");
                continue;
            }
            if (string.IsNullOrEmpty(found.Value))
            {
                result[name] = new IniOptionStatus(kind, "blank", found.Line);
                continue;
            }
            object converted = ConvertIniValue(found.Value, kind, found.Line, name);
            result[name] = new IniOptionStatus(kind, "declared", found.Line, converted);
        }

        return result;
    }

    public static OrgSchema LoadOrgSchema(string sourcePath)
    {
        var full = Path.GetFullPath(sourcePath);
        byte[] raw;
        string origin;
        if (full.EndsWith(".json", StringComparison.OrdinalIgnoreCase))
        {
            raw = File.ReadAllBytes(full);
            origin = full;
        }
        else if (Directory.Exists(full))
        {
            var memberPath = ConfineUnder(full, OrgMember[StartupConfigParser.PayloadPrefix.Length..]);
            raw = File.ReadAllBytes(memberPath);
            origin = memberPath;
        }
        else
        {
            raw = ReadTarMember(full, OrgMember);
            origin = $"{full}!/{OrgMember}";
        }

        using var doc = JsonDocument.Parse(raw);
        if (doc.RootElement.ValueKind != JsonValueKind.Object)
        {
            throw new InvalidDataException("organization schema must be a nonempty JSON object");
        }

        var fields = new Dictionary<int, OrgField>();
        var names = new HashSet<string>(StringComparer.Ordinal);
        foreach (var prop in doc.RootElement.EnumerateObject())
        {
            if (!int.TryParse(prop.Name, out int number) || number < 0 || fields.ContainsKey(number))
            {
                throw new InvalidDataException($"field '{prop.Name}': negative or duplicate integer field number");
            }
            var field = ParseOrgField(number, prop.Value);
            if (!names.Add(field.Name))
            {
                throw new InvalidDataException($"field '{prop.Name}': duplicate field name");
            }
            fields[number] = field;
        }

        if (fields.Count == 0)
        {
            throw new InvalidDataException("organization schema must be a nonempty JSON object");
        }

        return new OrgSchema(origin, raw.Length, Convert.ToHexStringLower(SHA256.HashData(raw)), fields);
    }

    public static ServiceStaticInputsReport LoadAll(string sourcePath, params string[] services)
    {
        var selected = services.Length == 0 ? ["gms", "gateway", "backend", "org"] : services;
        var full = Path.GetFullPath(sourcePath);

        WorldConfigurationSummary? gms = null;
        GatewayConfigSummary? gateway = null;
        BackendIniReport? backend = null;
        OrgSchema? org = null;

        foreach (var service in selected)
        {
            switch (service)
            {
                case "gms":
                    gms = ConfiguredWorld.Summarize(StartupConfigParser.Load(full, StartupConfigParser.GmsEntry),
                        StartupConfigParser.GmsEntry);
                    break;
                case "gateway":
                    var cfg = StartupConfigParser.Load(full, GatewayEntry);
                    gateway = new GatewayConfigSummary(
                        GatewayEntry, cfg.Files, cfg.Includes, cfg.Plugins, cfg.CfgExt, cfg.ResourceRoot?.Value);
                    break;
                case "backend":
                    backend = LoadBackendIni(full);
                    break;
                case "org":
                    org = LoadOrgSchema(full);
                    break;
                default:
                    throw new ArgumentException($"unknown service: '{service}'", nameof(services));
            }
        }

        return new ServiceStaticInputsReport(gms, gateway, backend, org);
    }

    private static object ConvertIniValue(string text, string kind, int line, string name)
    {
        if (kind == "boolean")
        {
            if (TrueValues.Contains(text)) return true;
            if (FalseValues.Contains(text)) return false;
            throw new InvalidDataException($"line {line}: {name}: invalid boolean");
        }
        if (!SignedInt64Regex().IsMatch(text) || !long.TryParse(text, out long value))
        {
            throw new InvalidDataException($"line {line}: {name}: invalid amd64 signed decimal integer");
        }
        return value;
    }

    private static OrgField ParseOrgField(int number, JsonElement spec)
    {
        if (spec.ValueKind != JsonValueKind.Object)
        {
            throw new InvalidDataException($"field {number}: definition must be an object");
        }
        string name = spec.GetProperty("name").GetString() ?? "";
        string kind = spec.GetProperty("kind").GetString() ?? "";
        if (string.IsNullOrWhiteSpace(name) || kind is not ("marker" or "scalar" or "array" or "string" or "list"))
        {
            throw new InvalidDataException($"field {number}: invalid name or kind");
        }

        if (kind == "list")
        {
            int? width = spec.TryGetProperty("width", out var wEl) ? wEl.GetInt32() : null;
            int size = spec.GetProperty("unit_size").GetInt32();
            int keyOffset = spec.GetProperty("key_offset").GetInt32();
            int keyWidth = spec.GetProperty("key_width").GetInt32();
            if (size < 1 || keyOffset < 0 || keyWidth < 1 || keyOffset + keyWidth > size)
            {
                throw new InvalidDataException($"field {number}: invalid list layout");
            }
            string unit = spec.GetProperty("unit").GetString() ?? "";
            var members = new List<OrgUnitMember>();
            foreach (var item in spec.GetProperty("unit_members").EnumerateArray())
            {
                if (item.GetArrayLength() != 2) throw new InvalidDataException($"field {number}: invalid unit member");
                string mName = item[0].GetString() ?? "";
                int mOffset = item[1].GetInt32();
                if (string.IsNullOrEmpty(mName) || mOffset < 0 || mOffset >= size)
                {
                    throw new InvalidDataException($"field {number}: invalid unit member offset");
                }
                members.Add(new OrgUnitMember(mName, mOffset));
            }
            return new OrgField(number, name, kind, width, Unit: unit, UnitSize: size,
                KeyWidth: keyWidth, KeyOffset: keyOffset, UnitMembers: members.ToArray());
        }

        int fWidth = spec.GetProperty("width").GetInt32();
        if ((kind is "scalar" or "array" && fWidth < 1) || fWidth < 0)
        {
            throw new InvalidDataException($"field {number}: invalid width");
        }
        int? capacity = kind == "array" ? spec.GetProperty("capacity").GetInt32() : null;
        return new OrgField(number, name, kind, fWidth, capacity);
    }

    private static string ConfineUnder(string rootDir, string relPosix)
    {
        var physical = Path.GetFullPath(Path.Combine(rootDir, relPosix.Replace('/', Path.DirectorySeparatorChar)));
        var baseWithSep = rootDir.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
            + Path.DirectorySeparatorChar;
        if (!physical.StartsWith(baseWithSep, StringComparison.OrdinalIgnoreCase))
        {
            throw new InvalidDataException("static input escapes the recovery payload");
        }
        return physical;
    }

    private static byte[] ReadTarMember(string archivePath, string memberName)
    {
        using var fs = File.OpenRead(archivePath);
        using var gz = new GZipStream(fs, CompressionMode.Decompress);
        using var tar = new TarReader(gz);
        while (tar.GetNextEntry() is TarEntry entry)
        {
            if (entry.Name != memberName) continue;
            if (entry.EntryType is not (TarEntryType.RegularFile or TarEntryType.V7RegularFile))
            {
                throw new InvalidDataException($"expected a regular member at {memberName}");
            }
            using var ms = new MemoryStream();
            entry.DataStream?.CopyTo(ms);
            return ms.ToArray();
        }
        throw new FileNotFoundException(memberName);
    }
}
