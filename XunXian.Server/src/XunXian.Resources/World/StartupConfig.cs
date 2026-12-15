using System.Formats.Tar;
using System.IO.Compression;
using System.Text;
using System.Text.RegularExpressions;

namespace XunXian.Resources.World;

public sealed class StartupConfigException(string code, string path, int line = 0, string? target = null)
    : Exception($"{path}:{line}: {code}" + (target != null ? $" ({target})" : ""))
{
    public string Code { get; } = code;
    public string FilePath { get; } = path;
    public int Line { get; } = line;
    public string? Target { get; } = target;
}

public sealed record ConfigValue(string Path, int Line, string Raw, string Value);

public sealed record GmsTextReference(
    string Field,
    string Macro,
    string Path,
    int Line,
    string DefinitionPath,
    int DefinitionLine);

public sealed record StartupConfig(
    string[] Files,
    ConfigValue[] Includes,
    ConfigValue[] Plugins,
    ConfigValue? ResourceRoot,
    ConfigValue? CfgExt,
    GmsTextReference[] GmsTextReferences,
    ConfigValue? CharacterEncoding,
    ConfigValue[] ServerTypeSettings,
    ConfigValue[] ServerIndexSettings);

public static partial class StartupConfigParser
{
    public const string PayloadPrefix = "home/xxserver-snapshot/payload/";
    public const string DefaultEntry = "runtime/xx/shm/TTYGZS/debugS/gzs_cfg1.txt";
    public const string GmsEntry = "runtime/xx/ITC/bin/XGMS/gms_cfg.txt";

    public static readonly IReadOnlyDictionary<string, string> GmsTextMacros =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["szTTY_MSGFROM_STOREBUY"] = "STR_GMS_szTTY_MSGFROM_STOREBUY",
            ["szTTY_MSGFROM_LOTTERY"] = "STR_GMS_szTTY_MSGFROM_LOTTERY",
            ["szTTY_MSGFROM_POINTDEAL"] = "STR_GMS_szTTY_MSGFROM_POINTDEAL",
            ["szTTY_DEAL_FAIL_TITLE"] = "STR_GMS_szTTY_DEAL_FAIL_TITLE",
        };

    private static readonly Encoding Gb18030Strict = CodePagesEncodingProvider.Instance.GetEncoding(
        54936, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)!;
    private static readonly Encoding Utf8SigStrict = new UTF8Encoding(true, true);

    [GeneratedRegex(@"\$\((\w+)\)", RegexOptions.CultureInvariant)]
    private static partial Regex VariableRegex();

    [GeneratedRegex(@"^([A-Za-z_]\w*)\s*(\{)?$", RegexOptions.CultureInvariant)]
    private static partial Regex SectionRegex();

    [GeneratedRegex(@"^[A-Za-z_]\w*$", RegexOptions.CultureInvariant)]
    private static partial Regex IdentifierRegex();

    public static StartupConfig Parse(string entry, Func<string, byte[]> read)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(entry);
        ArgumentNullException.ThrowIfNull(read);

        var files = new List<string>();
        var includes = new List<ConfigValue>();
        var plugins = new List<ConfigValue>();
        var serverTypes = new List<ConfigValue>();
        var serverIndices = new List<ConfigValue>();
        var textDefinitions = new Dictionary<string, (string Path, int Line)>(StringComparer.Ordinal);
        var textReferences = new List<GmsTextReference>();
        var macros = new Dictionary<string, string>(StringComparer.Ordinal);

        (string Path, int Line, string Value)? cfgext = null;
        ConfigValue? resourceRoot = null;
        ConfigValue? characterEncoding = null;

        string Expand(string value, string path, int line, HashSet<string>? visiting = null)
        {
            return VariableRegex().Replace(value, match =>
            {
                string name = match.Groups[1].Value;
                visiting ??= new HashSet<string>(StringComparer.Ordinal);
                if (!visiting.Add(name))
                {
                    throw new StartupConfigException("variable_cycle", path, line);
                }
                if (!macros.TryGetValue(name, out var macroVal))
                {
                    throw new StartupConfigException("undefined_variable", path, line);
                }
                string expanded = Expand(macroVal, path, line, visiting);
                visiting.Remove(name);
                return expanded;
            });
        }

        void Visit(string path, HashSet<string> stack, string[] sections, (string Path, int Line)? origin)
        {
            var site = origin ?? (path, 0);
            if (!stack.Add(path))
            {
                throw new StartupConfigException("include_cycle", site.Path, site.Line, path);
            }

            byte[] data;
            try
            {
                data = read(path);
            }
            catch (FileNotFoundException)
            {
                throw new StartupConfigException("missing_config", site.Path, site.Line, path);
            }

            string source;
            try
            {
                if (data.Length >= 3 && data[0] == 0xef && data[1] == 0xbb && data[2] == 0xbf)
                {
                    source = Utf8SigStrict.GetString(data, 3, data.Length - 3);
                }
                else
                {
                    source = Gb18030Strict.GetString(data);
                }
            }
            catch (DecoderFallbackException)
            {
                throw new StartupConfigException("invalid_config_encoding", path);
            }

            files.Add(path);
            var scopes = new List<string>(sections);
            string? pending = null;
            var conditions = new Stack<(bool ParentActive, bool BranchTaken, bool SawElse)>();
            bool active = true;

            var lines = SplitSourceLines(source);
            for (int idx = 0; idx < lines.Length; idx++)
            {
                int number = idx + 1;
                string line = lines[idx].Trim();
                if (line.Length == 0 || line.StartsWith("//", StringComparison.Ordinal))
                {
                    continue;
                }

                if (line.StartsWith('#'))
                {
                    var parts = SplitWhitespaceTwo(line);
                    string directive = parts.First;
                    string arg = parts.Tail;

                    if (directive is "#ifdef" or "#ifndef")
                    {
                        if (!IdentifierRegex().IsMatch(arg))
                        {
                            throw new StartupConfigException("invalid_conditional", path, number);
                        }
                        bool branch = macros.ContainsKey(arg) == (directive == "#ifdef");
                        conditions.Push((active, branch, false));
                        active = active && branch;
                    }
                    else if (directive == "#else")
                    {
                        if (arg.Length > 0 || conditions.Count == 0 || conditions.Peek().SawElse)
                        {
                            throw new StartupConfigException("unexpected_else", path, number);
                        }
                        var (parent, branch, _) = conditions.Pop();
                        conditions.Push((parent, branch, true));
                        active = parent && !branch;
                    }
                    else if (directive == "#endif")
                    {
                        if (arg.Length > 0 || conditions.Count == 0)
                        {
                            throw new StartupConfigException("unexpected_endif", path, number);
                        }
                        active = conditions.Pop().ParentActive;
                    }
                    else if (directive is not ("#define" or "#include"))
                    {
                        throw new StartupConfigException("unsupported_directive", path, number);
                    }
                    else if (active && directive == "#define")
                    {
                        var defParts = SplitWhitespaceTwo(arg);
                        if (defParts.First.Length == 0 || !IdentifierRegex().IsMatch(defParts.First))
                        {
                            throw new StartupConfigException("invalid_definition", path, number);
                        }
                        string name = defParts.First;
                        string val = defParts.Tail;
                        macros[name] = val;
                        if (name == "CFGEXT")
                        {
                            cfgext = (path, number, val);
                        }
                        else if (GmsTextMacros.Values.Contains(name, StringComparer.Ordinal))
                        {
                            textDefinitions[name] = (path, number);
                        }
                    }
                    else if (active)
                    {
                        string name = Expand(arg, path, number);
                        if (name.Length >= 2 && name.StartsWith('"') && name.EndsWith('"'))
                        {
                            name = name[1..^1];
                        }
                        string target = RelativePath(path, name, number);
                        includes.Add(new ConfigValue(path, number, arg, target));
                        Visit(target, stack, scopes.ToArray(), (path, number));
                    }
                    continue;
                }

                if (!active)
                {
                    continue;
                }

                if (line == "{")
                {
                    if (pending == null)
                    {
                        throw new StartupConfigException("unnamed_section", path, number);
                    }
                    scopes.Add(pending);
                    pending = null;
                }
                else if (line == "}")
                {
                    if (pending != null || scopes.Count <= sections.Length)
                    {
                        throw new StartupConfigException("unexpected_section_end", path, number);
                    }
                    scopes.RemoveAt(scopes.Count - 1);
                }
                else if (SectionRegex().Match(line) is { Success: true } secMatch)
                {
                    if (pending != null)
                    {
                        throw new StartupConfigException("missing_section_start", path, number);
                    }
                    if (secMatch.Groups[2].Success)
                    {
                        scopes.Add(secMatch.Groups[1].Value);
                    }
                    else
                    {
                        pending = secMatch.Groups[1].Value;
                    }
                }
                else
                {
                    int eq = line.IndexOf('=');
                    if (eq < 0)
                    {
                        continue;
                    }
                    string keyName = line[..eq].Trim();
                    string value = line[(eq + 1)..];
                    if (scopes.Count == 1 && scopes[0] == "GMSGamePlay" && GmsTextMacros.TryGetValue(keyName, out var macro))
                    {
                        if (value.Trim() != $"$({macro})")
                        {
                            throw new StartupConfigException("unsupported_gms_text_reference", path, number);
                        }
                        if (!textDefinitions.TryGetValue(macro, out var defLoc))
                        {
                            throw new StartupConfigException("undefined_variable", path, number);
                        }
                        textReferences.Add(new GmsTextReference(keyName, macro, path, number, defLoc.Path, defLoc.Line));
                    }
                    else if (scopes.Count == 1 &&
                             ((scopes[0] == "ServerSet" && keyName == "iSvrType") ||
                              (scopes[0] == "GZS" && keyName == "nSvrIdx")))
                    {
                        int commentIdx = value.IndexOf("//", StringComparison.Ordinal);
                        string raw = (commentIdx >= 0 ? value[..commentIdx] : value).Trim();
                        string resolved;
                        try
                        {
                            resolved = Expand(raw, path, number);
                        }
                        catch (StartupConfigException)
                        {
                            resolved = raw;
                        }
                        var setting = new ConfigValue(path, number, raw, resolved);
                        if (keyName == "iSvrType") serverTypes.Add(setting);
                        else serverIndices.Add(setting);
                    }
                    else if (scopes.Count == 1 &&
                             ((scopes[0] == "PlugIn" && keyName == "DLL") ||
                              (scopes[0] == "ServerSet" && keyName is "szResPath" or "szCharSet")))
                    {
                        string raw = value.Trim();
                        var setting = new ConfigValue(path, number, raw, Expand(raw, path, number));
                        if (scopes[0] == "PlugIn")
                        {
                            plugins.Add(setting);
                        }
                        else if (keyName == "szCharSet")
                        {
                            if (characterEncoding != null)
                            {
                                throw new StartupConfigException("ambiguous_character_encoding", path, number);
                            }
                            characterEncoding = setting;
                        }
                        else
                        {
                            if (resourceRoot != null)
                            {
                                throw new StartupConfigException("ambiguous_resource_root", path, number);
                            }
                            resourceRoot = setting;
                        }
                    }
                }
            }

            if (conditions.Count > 0 || pending != null || scopes.Count != sections.Length)
            {
                throw new StartupConfigException("unterminated_block", path, lines.Length);
            }
            stack.Remove(path);
        }

        Visit(RelativePath("", entry, 0), new HashSet<string>(StringComparer.Ordinal), [], null);
        ConfigValue? suffix = cfgext.HasValue
            ? new ConfigValue(cfgext.Value.Path, cfgext.Value.Line, cfgext.Value.Value,
                Expand(cfgext.Value.Value, cfgext.Value.Path, cfgext.Value.Line))
            : null;

        return new StartupConfig(
            files.ToArray(),
            includes.ToArray(),
            plugins.ToArray(),
            resourceRoot,
            suffix,
            textReferences.ToArray(),
            characterEncoding,
            serverTypes.ToArray(),
            serverIndices.ToArray());
    }

    public static StartupConfig Load(string sourcePath, string entry = DefaultEntry)
    {
        var fullSource = Path.GetFullPath(sourcePath);
        if (Directory.Exists(fullSource))
        {
            return Parse(entry, rel =>
            {
                var physical = Path.GetFullPath(Path.Combine(fullSource, rel.Replace('/', Path.DirectorySeparatorChar)));
                var baseWithSep = fullSource.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
                    + Path.DirectorySeparatorChar;
                if (!physical.StartsWith(baseWithSep, StringComparison.OrdinalIgnoreCase))
                {
                    throw new StartupConfigException("invalid_config_path", rel);
                }
                return File.ReadAllBytes(physical);
            });
        }

        var members = new Dictionary<string, byte[]>(StringComparer.Ordinal);
        using (var fs = File.OpenRead(fullSource))
        using (var gz = new GZipStream(fs, CompressionMode.Decompress))
        using (var tar = new TarReader(gz))
        {
            while (tar.GetNextEntry() is TarEntry tarEntry)
            {
                if (!tarEntry.Name.StartsWith(PayloadPrefix, StringComparison.Ordinal))
                {
                    continue;
                }
                string rel = tarEntry.Name[PayloadPrefix.Length..];
                if (tarEntry.EntryType is not (TarEntryType.RegularFile or TarEntryType.V7RegularFile))
                {
                    continue;
                }
                using var ms = new MemoryStream();
                tarEntry.DataStream?.CopyTo(ms);
                members[rel] = ms.ToArray();
            }
        }

        return Parse(entry, rel =>
        {
            if (!members.TryGetValue(rel, out var data))
            {
                throw new FileNotFoundException(rel);
            }
            return data;
        });
    }

    private static string RelativePath(string parent, string name, int line)
    {
        if (string.IsNullOrEmpty(name) || name.Contains('\\') || name.Contains(':') || name.Contains('\0'))
        {
            throw new StartupConfigException("invalid_config_path", parent, line);
        }

        int slash = parent.LastIndexOf('/');
        string parentDir = slash >= 0 ? parent[..slash] : "";
        string combined = string.IsNullOrEmpty(parentDir) ? name : $"{parentDir}/{name}";
        var stack = new List<string>();
        foreach (var part in combined.Split('/', StringSplitOptions.RemoveEmptyEntries))
        {
            if (part == ".") continue;
            if (part == "..")
            {
                if (stack.Count == 0) throw new StartupConfigException("invalid_config_path", parent, line);
                stack.RemoveAt(stack.Count - 1);
                continue;
            }
            stack.Add(part);
        }

        if (name.StartsWith('/') || stack.Count == 0)
        {
            throw new StartupConfigException("invalid_config_path", parent, line);
        }
        return string.Join('/', stack);
    }

    private static string[] SplitSourceLines(string source)
    {
        if (source.Length == 0) return [];
        var normalized = source.Replace("\r\n", "\n", StringComparison.Ordinal).Replace("\r", "\n", StringComparison.Ordinal);
        var parts = normalized.Split('\n');
        return parts.Length > 0 && parts[^1].Length == 0 ? parts[..^1] : parts;
    }

    private static (string First, string Tail) SplitWhitespaceTwo(string line)
    {
        int i = 0;
        while (i < line.Length && !char.IsWhiteSpace(line[i])) i++;
        if (i == line.Length) return (line, "");
        string first = line[..i];
        while (i < line.Length && char.IsWhiteSpace(line[i])) i++;
        return (first, line[i..]);
    }
}
