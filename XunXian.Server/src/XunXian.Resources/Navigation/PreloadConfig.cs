using System.Text;
using System.Text.RegularExpressions;

namespace Server;

public sealed record PreloadSetting(string Name, string File, int Line, int? Value);
public sealed record PreloadHost(string Entry, List<string> Files, List<PreloadSetting> Settings,
    string Status, int? Value, int? ServerIndex, string Source, string? ErrorFile, int? ErrorLine);

// Startup-config subset for the two GZS entries. Never serialize unrelated settings or macro values.
internal sealed class PreloadConfig(string root)
{
    readonly Dictionary<string, string> macros = new();
    readonly List<string> files = new();
    readonly List<PreloadSetting> settings = new();
    readonly HashSet<string> stack = new(StringComparer.OrdinalIgnoreCase);
    string current = "";
    int line;

    internal PreloadHost Read(string entry)
    {
        try { Visit(entry, []); }
        catch (Exception e) when (Preload71.InputError(e))
        {
            return new(entry, files, settings, ResourceCatalog.Failure(e), null, null, "unknown", current, line);
        }
        var types = settings.Where(s => s.Name == "iSvrType").ToArray();
        var indices = settings.Where(s => s.Name == "nSvrIdx").ToArray();
        int? type = types.Length switch { 0 => 0, 1 => types[0].Value, _ => null };
        int? index = indices.Length == 1 ? indices[0].Value : null;
        string status = type is null ? "server_type_unresolved" : type > 0 && index is null ? "server_index_unresolved" :
            type > 0 && type != index ? "server_index_mismatch" : "known";
        return new(entry, files, settings, status, type, index, types.Length == 0 ? "default_zero" : "ServerSet.iSvrType", null, null);
    }

    string Expand(string text)
    {
        int budget = 128;
        string Resolve(string value, int depth) => Regex.Replace(value, @"\$\((\w+)\)", m =>
        {
            if (--budget < 0 || depth >= 32 || !macros.TryGetValue(m.Groups[1].Value, out var replacement))
                throw new InvalidDataException();
            return Resolve(replacement, depth + 1);
        });
        return Resolve(text, 0);
    }

    static (string, string) Parts(string text)
    {
        var parts = text.Split((char[]?)null, 2, StringSplitOptions.RemoveEmptyEntries);
        return (parts.FirstOrDefault() ?? "", parts.Length == 2 ? parts[1] : "");
    }

    void Visit(string file, List<string> inherited)
    {
        current = file;
        line = 0;
        if (!stack.Add(file) || stack.Count > 32 || files.Count >= 256) throw new InvalidDataException();
        byte[] data = File.ReadAllBytes(ResourceCatalog.MemberPath(root, file));
        files.Add(file);
        var encoding = data is [0xef, 0xbb, 0xbf, ..] ? new UTF8Encoding(false, true) :
            CodePagesEncodingProvider.Instance.GetEncoding(54936, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)!;
        using var reader = new StringReader(encoding.GetString(data).TrimStart('\ufeff'));
        var scopes = new List<string>(inherited);
        var branches = new Stack<(bool Parent, bool Taken, bool Else)>();
        bool active = true;
        string? pending = null;
        while (reader.ReadLine() is string raw)
        {
            line++;
            string text = raw.Trim();
            if (text.Length == 0 || text.StartsWith("//", StringComparison.Ordinal)) continue;
            if (text.StartsWith('#'))
            {
                var (op, arg) = Parts(text);
                switch (op)
                {
                    case "#ifdef": case "#ifndef":
                        if (!Regex.IsMatch(arg, @"^[A-Za-z_]\w*$")) throw new InvalidDataException();
                        bool take = macros.ContainsKey(arg) == (op == "#ifdef");
                        branches.Push((active, take, false));
                        active &= take;
                        break;
                    case "#else":
                        if (arg != "" || !branches.TryPop(out var branch) || branch.Else) throw new InvalidDataException();
                        active = branch.Parent && !branch.Taken;
                        branches.Push((branch.Parent, branch.Taken, true));
                        break;
                    case "#endif":
                        if (arg != "" || !branches.TryPop(out var end)) throw new InvalidDataException();
                        active = end.Parent;
                        break;
                    case "#define":
                        if (!active) break;
                        var (macro, replacement) = Parts(arg);
                        if (!Regex.IsMatch(macro, @"^[A-Za-z_]\w*$")) throw new InvalidDataException();
                        macros[macro] = replacement;
                        break;
                    case "#include":
                        if (!active) break;
                        string name = Expand(arg);
                        if (name.Length >= 2 && name[0] == '"' && name[^1] == '"') name = name[1..^1];
                        if (name.Length == 0 || name.StartsWith('/') || name.Contains(':') || name.Contains('\\')) throw new InvalidDataException();
                        string path = Path.GetFullPath(Path.Combine(Path.GetDirectoryName(file)!, name), root);
                        string relative = Path.GetRelativePath(root, path).Replace('\\', '/');
                        if (relative == ".." || relative.StartsWith("../", StringComparison.Ordinal) || Path.IsPathRooted(relative)) throw new InvalidDataException();
                        int origin = line;
                        Visit(relative, scopes);
                        (current, line) = (file, origin);
                        break;
                    default: throw new InvalidDataException();
                }
                continue;
            }
            if (!active) continue;
            if (text == "{") { scopes.Add(pending ?? throw new InvalidDataException()); pending = null; }
            else if (text == "}")
            {
                if (pending != null || scopes.Count == inherited.Count) throw new InvalidDataException();
                scopes.RemoveAt(scopes.Count - 1);
            }
            else if (Regex.Match(text, @"^([A-Za-z_]\w*)\s*(\{)?$") is { Success: true } section)
            {
                if (pending != null) throw new InvalidDataException();
                if (section.Groups[2].Success) scopes.Add(section.Groups[1].Value);
                else pending = section.Groups[1].Value;
            }
            else if (scopes.Count == 1 && text.IndexOf('=') is int at && at >= 0)
            {
                string key = text[..at].Trim();
                if ((scopes[0], key) is not (("ServerSet", "iSvrType") or ("GZS", "nSvrIdx"))) continue;
                string value = text[(at + 1)..].Split("//", 2)[0].Trim();
                int? parsed;
                try { parsed = KeyIndex.Decimal(Expand(value)); }
                catch (InvalidDataException) { parsed = null; }
                settings.Add(new(key, file, line, parsed));
            }
        }
        if (branches.Count != 0 || pending != null || scopes.Count != inherited.Count) throw new InvalidDataException();
        stack.Remove(file);
    }
}
