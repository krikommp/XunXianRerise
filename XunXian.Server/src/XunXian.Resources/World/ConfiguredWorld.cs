using XunXian.Resources.Mount;
using XunXian.Resources.Text;

namespace XunXian.Resources.World;

public sealed record WorldConfigurationSummary(
    string Entry,
    string[] Files,
    ConfigValue[] Includes,
    ConfigValue[] Plugins,
    ConfigValue? CfgExt,
    GmsTextReference[] GmsTextReferences,
    ConfigValue? ResourceRootSetting,
    string? WorldRootInPayload,
    string? RootSource,
    ConfigValue[] ServerTypeSettings,
    ConfigValue[] ServerIndexSettings,
    string? CharacterEncoding,
    ConfigValue? CharacterEncodingSetting);

public static class ConfiguredWorld
{
    public static readonly string TradeEntry = "runtime/xx/shm/TTYGZS/debugS/gzs_cfg9.txt";

    public static readonly IReadOnlyDictionary<string, string> WorldEntries =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["world"] = StartupConfigParser.DefaultEntry,
            ["trade"] = TradeEntry,
        };

    public static (string WorldRootInPayload, string Origin) ResolveConfiguredRoot(
        StartupConfig config,
        string entry = StartupConfigParser.DefaultEntry)
    {
        ArgumentNullException.ThrowIfNull(config);
        var value = config.ResourceRoot;
        if (value == null || string.IsNullOrEmpty(value.Value))
        {
            var parts = entry.Split('/');
            string parentTwo = parts.Length >= 3 ? string.Join('/', parts[..^2]) : "";
            return (parentTwo, "executable_directory_parent");
        }

        string normalized = NormalizePosixAbsolute(value.Value);
        if (!normalized.StartsWith('/'))
        {
            throw new InvalidDataException($"relative szResPath requires a verified working directory: {value.Path}:{value.Line}");
        }

        const string rootPrefix = "/opt/xxserver";
        if (normalized == rootPrefix)
        {
            throw new InvalidDataException("szResPath refers to the entire recovery payload");
        }
        if (!normalized.StartsWith(rootPrefix + "/", StringComparison.Ordinal))
        {
            throw new InvalidDataException("szResPath refers to a location outside the recovery payload");
        }

        return (normalized[(rootPrefix.Length + 1)..], "ServerSet.szResPath");
    }

    public static WorldConfigurationSummary Summarize(
        StartupConfig config,
        string entry = StartupConfigParser.DefaultEntry)
    {
        ArgumentNullException.ThrowIfNull(config);
        if (entry == StartupConfigParser.GmsEntry)
        {
            return new WorldConfigurationSummary(
                Entry: entry,
                Files: config.Files,
                Includes: config.Includes,
                Plugins: config.Plugins,
                CfgExt: config.CfgExt,
                GmsTextReferences: config.GmsTextReferences,
                ResourceRootSetting: null,
                WorldRootInPayload: null,
                RootSource: null,
                ServerTypeSettings: [],
                ServerIndexSettings: [],
                CharacterEncoding: null,
                CharacterEncodingSetting: null);
        }

        var (root, origin) = ResolveConfiguredRoot(config, entry);
        var charset = config.CharacterEncoding;
        return new WorldConfigurationSummary(
            Entry: entry,
            Files: config.Files,
            Includes: config.Includes,
            Plugins: config.Plugins,
            CfgExt: config.CfgExt,
            GmsTextReferences: [],
            ResourceRootSetting: config.ResourceRoot,
            WorldRootInPayload: root,
            RootSource: origin,
            ServerTypeSettings: config.ServerTypeSettings,
            ServerIndexSettings: config.ServerIndexSettings,
            CharacterEncoding: charset != null && charset.Value.Length > 0
                ? charset.Value
                : TextResources.DefaultCharacterEncoding,
            CharacterEncodingSetting: charset);
    }

    public static (WorldResources Mount, WorldConfigurationSummary Summary) Open(
        string sourcePath,
        IEnumerable<string>? namespaces = null,
        string service = "world")
    {
        if (!WorldEntries.TryGetValue(service, out var entry))
        {
            throw new KeyNotFoundException($"unknown world service '{service}'");
        }

        var fullSource = Path.GetFullPath(sourcePath);
        var config = StartupConfigParser.Load(fullSource, entry);
        var summary = Summarize(config, entry);
        string worldRoot = summary.WorldRootInPayload!;

        if (Directory.Exists(fullSource))
        {
            var physical = Path.GetFullPath(Path.Combine(fullSource, worldRoot.Replace('/', Path.DirectorySeparatorChar)));
            var baseWithSep = fullSource.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
                + Path.DirectorySeparatorChar;
            if (!physical.StartsWith(baseWithSep, StringComparison.OrdinalIgnoreCase) || !Directory.Exists(physical))
            {
                throw new InvalidDataException($"world directory unavailable under payload: {worldRoot}");
            }
            return (new WorldResources(physical, namespaces), summary);
        }

        return (new WorldResources(fullSource, namespaces, StartupConfigParser.PayloadPrefix + worldRoot), summary);
    }

    private static string NormalizePosixAbsolute(string input)
    {
        if (!input.StartsWith('/')) return input;
        var stack = new List<string>();
        foreach (var part in input.Split('/', StringSplitOptions.RemoveEmptyEntries))
        {
            if (part == ".") continue;
            if (part == "..")
            {
                if (stack.Count > 0) stack.RemoveAt(stack.Count - 1);
                continue;
            }
            stack.Add(part);
        }
        return "/" + string.Join('/', stack);
    }
}
