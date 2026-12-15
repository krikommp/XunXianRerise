using System.Text;
using System.Text.RegularExpressions;

namespace XunXian.Scripting.Compiler;

public sealed record PreprocessedScript(string Source, string[] IncludedFiles, IReadOnlyDictionary<string, string> Macros);

public static partial class PixelScriptPreprocessor
{
    private sealed record MacroDef(string[]? Params, string Body);

    [GeneratedRegex(@"^define\s+([A-Za-z_]\w*)(?:\(([^)]*)\))?(?:\s+(.*))?$", RegexOptions.CultureInvariant)]
    private static partial Regex DefineRegex();

    [GeneratedRegex(@"^include\s+""([^""]+)""\s*$", RegexOptions.CultureInvariant)]
    private static partial Regex IncludeRegex();

    [GeneratedRegex(@"^[A-Za-z_]\w*$", RegexOptions.CultureInvariant)]
    private static partial Regex IdentRegex();

    public static string[] StripCommentsAndSplice(string text)
    {
        ArgumentNullException.ThrowIfNull(text);
        var normalized = text.Replace("\r\n", "\n", StringComparison.Ordinal).Replace("\r", "\n", StringComparison.Ordinal);
        var sb = new StringBuilder(normalized.Length);
        bool inLine = false, inBlock = false;
        char quote = '\0';

        for (int i = 0; i < normalized.Length; i++)
        {
            char ch = normalized[i];
            char nxt = i + 1 < normalized.Length ? normalized[i + 1] : '\0';

            if (inLine)
            {
                if (ch == '\n')
                {
                    inLine = false;
                    sb.Append('\n');
                }
            }
            else if (inBlock)
            {
                if (ch == '*' && nxt == '/')
                {
                    inBlock = false;
                    sb.Append(' ');
                    i++;
                }
                else if (ch == '\n')
                {
                    sb.Append('\n');
                }
            }
            else if (quote != '\0')
            {
                sb.Append(ch);
                if (ch == '\\' && i + 1 < normalized.Length)
                {
                    sb.Append(nxt);
                    i++;
                    continue;
                }
                if (ch == quote)
                {
                    quote = '\0';
                }
            }
            else
            {
                if (ch is '"' or '\'')
                {
                    quote = ch;
                    sb.Append(ch);
                }
                else if (ch == '/' && nxt == '/')
                {
                    inLine = true;
                    i++;
                }
                else if (ch == '/' && nxt == '*')
                {
                    inBlock = true;
                    i++;
                }
                else
                {
                    sb.Append(ch);
                }
            }
        }

        var rawLines = sb.ToString().Split('\n');
        var joined = new List<string>(rawLines.Length);
        var buf = new StringBuilder();
        foreach (var line in rawLines)
        {
            var rtrimmed = line.TrimEnd();
            if (rtrimmed.EndsWith('\\'))
            {
                buf.Append(rtrimmed, 0, rtrimmed.Length - 1).Append(' ');
            }
            else
            {
                if (buf.Length > 0)
                {
                    buf.Append(line);
                    joined.Add(buf.ToString());
                    buf.Clear();
                }
                else
                {
                    joined.Add(line);
                }
            }
        }
        if (buf.Length > 0)
        {
            joined.Add(buf.ToString());
        }
        return joined.ToArray();
    }

    public static PreprocessedScript Preprocess(
        Func<string, string> readScript,
        string scriptPath,
        IReadOnlyDictionary<string, string>? defines = null)
    {
        ArgumentNullException.ThrowIfNull(readScript);
        ArgumentException.ThrowIfNullOrWhiteSpace(scriptPath);

        var macros = new Dictionary<string, MacroDef>(StringComparer.Ordinal);
        if (defines != null)
        {
            foreach (var kv in defines)
            {
                macros[kv.Key] = new MacroDef(null, kv.Value);
            }
        }

        var includedFiles = new List<string>();
        var emitted = new List<string>();

        void ProcessFile(string path, HashSet<string> stack)
        {
            string norm = NormalizePosix(path);
            if (!stack.Add(norm))
            {
                throw new PixelScriptException($"cyclic #include detected: {norm}");
            }
            includedFiles.Add(norm);
            string source = readScript(norm);
            var condStack = new Stack<(bool ParentActive, bool Taken, bool CurrentActive)>();
            bool CurrentlyActive() => condStack.Count == 0 || condStack.Peek().CurrentActive;

            foreach (var rawLine in StripCommentsAndSplice(source))
            {
                string trimmed = rawLine.TrimStart();
                if (trimmed.StartsWith('#'))
                {
                    string directive = trimmed[1..].Trim();
                    bool active = CurrentlyActive();

                    if (directive.StartsWith("ifdef ", StringComparison.Ordinal) || directive.StartsWith("ifdef\t", StringComparison.Ordinal))
                    {
                        string sym = directive[5..].Trim();
                        bool cond = active && macros.ContainsKey(sym);
                        condStack.Push((active, cond, cond));
                        continue;
                    }
                    if (directive.StartsWith("ifndef ", StringComparison.Ordinal) || directive.StartsWith("ifndef\t", StringComparison.Ordinal))
                    {
                        string sym = directive[6..].Trim();
                        bool cond = active && !macros.ContainsKey(sym);
                        condStack.Push((active, cond, cond));
                        continue;
                    }
                    if (directive.StartsWith("if ", StringComparison.Ordinal) || directive.StartsWith("if\t", StringComparison.Ordinal))
                    {
                        bool cond = active && EvalIfExpr(directive[2..].Trim(), macros) != 0;
                        condStack.Push((active, cond, cond));
                        continue;
                    }
                    if (directive.StartsWith("elif ", StringComparison.Ordinal) || directive.StartsWith("elif\t", StringComparison.Ordinal))
                    {
                        if (condStack.Count == 0) throw new PixelScriptException("unexpected #elif");
                        var (parent, taken, _) = condStack.Pop();
                        bool cond = parent && !taken && EvalIfExpr(directive[4..].Trim(), macros) != 0;
                        condStack.Push((parent, taken || cond, cond));
                        continue;
                    }
                    if (directive == "else")
                    {
                        if (condStack.Count == 0) throw new PixelScriptException("unexpected #else");
                        var (parent, taken, _) = condStack.Pop();
                        bool cond = parent && !taken;
                        condStack.Push((parent, true, cond));
                        continue;
                    }
                    if (directive == "endif")
                    {
                        if (condStack.Count == 0) throw new PixelScriptException("unexpected #endif");
                        condStack.Pop();
                        continue;
                    }

                    if (!active) continue;

                    if (DefineRegex().Match(directive) is { Success: true } defMatch)
                    {
                        string name = defMatch.Groups[1].Value;
                        string[]? paramList = defMatch.Groups[2].Success
                            ? (string.IsNullOrWhiteSpace(defMatch.Groups[2].Value)
                                ? []
                                : defMatch.Groups[2].Value.Split(',').Select(p => p.Trim()).ToArray())
                            : null;
                        string body = defMatch.Groups[3].Success ? defMatch.Groups[3].Value.Trim() : "";
                        macros[name] = new MacroDef(paramList, body);
                        continue;
                    }

                    if (directive.StartsWith("undef ", StringComparison.Ordinal) || directive.StartsWith("undef\t", StringComparison.Ordinal))
                    {
                        macros.Remove(directive[5..].Trim());
                        continue;
                    }

                    if (IncludeRegex().Match(directive) is { Success: true } incMatch)
                    {
                        string target = incMatch.Groups[1].Value.Replace('\\', '/');
                        int slash = norm.LastIndexOf('/');
                        string dir = slash >= 0 ? norm[..slash] : "";
                        string joined = string.IsNullOrEmpty(dir) ? target : $"{dir}/{target}";
                        ProcessFile(joined, stack);
                        continue;
                    }

                    continue;
                }

                if (!CurrentlyActive()) continue;
                emitted.Add(ExpandMacros(rawLine, macros, new HashSet<string>(StringComparer.Ordinal)));
            }

            stack.Remove(norm);
        }

        ProcessFile(scriptPath, new HashSet<string>(StringComparer.Ordinal));
        var flatMacros = macros.ToDictionary(kv => kv.Key, kv => kv.Value.Body, StringComparer.Ordinal);
        return new PreprocessedScript(string.Join('\n', emitted), includedFiles.ToArray(), flatMacros);
    }

    private static int EvalIfExpr(string expr, Dictionary<string, MacroDef> macros)
    {
        expr = Regex.Replace(expr, @"defined\s*\(\s*([A-Za-z_]\w*)\s*\)",
            m => macros.ContainsKey(m.Groups[1].Value) ? " 1 " : " 0 ");
        expr = Regex.Replace(expr, @"defined\s+([A-Za-z_]\w*)",
            m => macros.ContainsKey(m.Groups[1].Value) ? " 1 " : " 0 ");
        string expanded = ExpandMacros(expr, macros, new HashSet<string>(StringComparer.Ordinal));
        var tokens = PixelScriptLexer.Tokenize(expanded);
        int pos = 0;

        PixelToken Peek() => pos < tokens.Length ? tokens[pos] : new PixelToken(PixelTokenKind.Eof, "", 0);
        bool Match(string val) { if (Peek().Text == val) { pos++; return true; } return false; }

        int ParseOr()
        {
            int val = ParseAnd();
            while (Match("||")) val = (val != 0 || ParseAnd() != 0) ? 1 : 0;
            return val;
        }
        int ParseAnd()
        {
            int val = ParseEq();
            while (Match("&&")) val = (val != 0 && ParseEq() != 0) ? 1 : 0;
            return val;
        }
        int ParseEq()
        {
            int val = ParseRel();
            while (Peek().Text is "==" or "!=")
            {
                string op = tokens[pos++].Text;
                int rhs = ParseRel();
                val = (op == "==" ? val == rhs : val != rhs) ? 1 : 0;
            }
            return val;
        }
        int ParseRel()
        {
            int val = ParseAdd();
            while (Peek().Text is "<" or "<=" or ">" or ">=")
            {
                string op = tokens[pos++].Text;
                int rhs = ParseAdd();
                val = op switch
                {
                    "<" => val < rhs ? 1 : 0,
                    "<=" => val <= rhs ? 1 : 0,
                    ">" => val > rhs ? 1 : 0,
                    _ => val >= rhs ? 1 : 0,
                };
            }
            return val;
        }
        int ParseAdd()
        {
            int val = ParseMul();
            while (Peek().Text is "+" or "-")
            {
                string op = tokens[pos++].Text;
                int rhs = ParseMul();
                val = op == "+" ? val + rhs : val - rhs;
            }
            return val;
        }
        int ParseMul()
        {
            int val = ParseUnary();
            while (Peek().Text is "*" or "/" or "%")
            {
                string op = tokens[pos++].Text;
                int rhs = ParseUnary();
                val = op switch
                {
                    "*" => val * rhs,
                    "/" => rhs != 0 ? val / rhs : 0,
                    _ => rhs != 0 ? val % rhs : 0,
                };
            }
            return val;
        }
        int ParseUnary()
        {
            if (Match("!")) return ParseUnary() == 0 ? 1 : 0;
            if (Match("-")) return -ParseUnary();
            if (Match("+")) return +ParseUnary();
            var tok = Peek();
            if (tok.Kind == PixelTokenKind.Punct && tok.Text == "(")
            {
                pos++;
                int v = ParseOr();
                Match(")");
                return v;
            }
            if (tok.Kind == PixelTokenKind.Number)
            {
                pos++;
                return tok.Text.StartsWith("0x", StringComparison.OrdinalIgnoreCase)
                    ? Convert.ToInt32(tok.Text[2..], 16)
                    : int.Parse(tok.Text);
            }
            if (tok.Kind == PixelTokenKind.Ident)
            {
                pos++;
                return 0;
            }
            throw new PixelScriptException($"invalid #if token: '{tok.Text}' in '{expr}'");
        }

        return ParseOr() != 0 ? 1 : 0;
    }

    private static string ExpandMacros(string line, Dictionary<string, MacroDef> macros, HashSet<string> active)
    {
        var sb = new StringBuilder(line.Length);
        int i = 0;
        int n = line.Length;
        while (i < n)
        {
            char ch = line[i];
            if (ch is '"' or '\'')
            {
                char q = ch;
                int start = i++;
                while (i < n)
                {
                    if (line[i] == '\\' && i + 1 < n) { i += 2; continue; }
                    if (line[i] == q) { i++; break; }
                    i++;
                }
                sb.Append(line, start, i - start);
                continue;
            }
            if (char.IsAsciiLetter(ch) || ch == '_')
            {
                int start = i++;
                while (i < n && (char.IsAsciiLetterOrDigit(line[i]) || line[i] == '_')) i++;
                string ident = line[start..i];
                if (macros.TryGetValue(ident, out var def) && !active.Contains(ident))
                {
                    if (def.Params == null)
                    {
                        active.Add(ident);
                        sb.Append(ExpandMacros(def.Body, macros, active));
                        active.Remove(ident);
                        continue;
                    }
                    int j = i;
                    while (j < n && char.IsWhiteSpace(line[j])) j++;
                    if (j < n && line[j] == '(' && TrySplitArgs(line, j + 1, out var args, out int endPos) && args.Length == def.Params.Length)
                    {
                        string sub = def.Body;
                        for (int p = 0; p < def.Params.Length; p++)
                        {
                            sub = Regex.Replace(sub, $@"\b{Regex.Escape(def.Params[p])}\b", args[p]);
                        }
                        active.Add(ident);
                        sb.Append(ExpandMacros(sub, macros, active));
                        active.Remove(ident);
                        i = endPos;
                        continue;
                    }
                }
                sb.Append(ident);
                continue;
            }
            sb.Append(ch);
            i++;
        }
        return sb.ToString();
    }

    private static bool TrySplitArgs(string line, int start, out string[] args, out int endPos)
    {
        var list = new List<string>();
        int depth = 1;
        var cur = new StringBuilder();
        char quote = '\0';
        for (int i = start; i < line.Length; i++)
        {
            char ch = line[i];
            if (quote != '\0')
            {
                cur.Append(ch);
                if (ch == '\\' && i + 1 < line.Length) { cur.Append(line[++i]); continue; }
                if (ch == quote) quote = '\0';
                continue;
            }
            if (ch is '"' or '\'') { quote = ch; cur.Append(ch); continue; }
            if (ch == '(') { depth++; cur.Append(ch); continue; }
            if (ch == ')')
            {
                depth--;
                if (depth == 0)
                {
                    string piece = cur.ToString().Trim();
                    if (piece.Length > 0 || list.Count > 0) list.Add(piece);
                    args = list.ToArray();
                    endPos = i + 1;
                    return true;
                }
                cur.Append(ch);
                continue;
            }
            if (ch == ',' && depth == 1)
            {
                list.Add(cur.ToString().Trim());
                cur.Clear();
                continue;
            }
            cur.Append(ch);
        }
        args = [];
        endPos = start;
        return false;
    }

    private static string NormalizePosix(string path)
    {
        var stack = new List<string>();
        foreach (var part in path.Replace('\\', '/').Split('/', StringSplitOptions.RemoveEmptyEntries))
        {
            if (part == ".") continue;
            if (part == "..")
            {
                if (stack.Count > 0) stack.RemoveAt(stack.Count - 1);
                continue;
            }
            stack.Add(part);
        }
        return string.Join('/', stack);
    }
}
