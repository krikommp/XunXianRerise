using System.Text;
using System.Text.RegularExpressions;
using XunXian.Core.Text;
using XunXian.Resources.Tables;

namespace XunXian.Resources.Text;

public sealed record CharacterTable(IReadOnlySet<string> Characters, int DataLines, int CommentLines);

public sealed record WordList(string[] Rows)
{
    public int DataLines => Rows.Length;
    public int DistinctWords => Rows.ToHashSet(StringComparer.Ordinal).Count;
}

public sealed record DecodedText(string Text, string Encoding);

public sealed record ScriptInclude(int Line, string Operand, string? Candidate);

public sealed record ScriptSource(string Text, string Encoding, ScriptInclude[] Includes);

public sealed record TextTableRecord(int FirstLine, int LastLine, string[] Cells);

public sealed record TextTable(string Text, string Encoding, TextTableRecord[] Records);

public sealed record RefreshTextTable(
    string Kind,
    TextTable Table,
    IReadOnlyDictionary<int, TextTableRecord[]> ById,
    int[] UnkeyedLines);

public sealed record TextResourceSummary(
    string Kind,
    string Status,
    string? Encoding = null,
    int NulCount = 0,
    int? Bytes = null,
    int? DirectIncludes = null,
    int? NonlocalOrNonliteralIncludes = null,
    int? Records = null,
    IReadOnlyDictionary<int, int>? RecordWidths = null,
    int? DistinctIds = null,
    int[]? UnkeyedLines = null,
    int? DuplicateIds = null);

public static partial class TextResources
{
    public const string DefaultCharacterEncoding = "GBK";
    public const string GoodCharPath = "etc/goodchar.txt";

    private static readonly byte[] StartupWhitespace = [(byte)' ', (byte)'\t', (byte)'\r', (byte)'\n'];

    private static readonly Encoding GbkStrict = CodePagesEncodingProvider.Instance.GetEncoding(
        936, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)!;
    private static readonly Encoding Gb18030Strict = CodePagesEncodingProvider.Instance.GetEncoding(
        54936, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)!;
    private static readonly Encoding Utf8Strict = new UTF8Encoding(false, true);
    private static readonly Encoding AsciiStrict = Encoding.GetEncoding(
        "us-ascii", EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback);

    [GeneratedRegex(@"^[ \t]*#[ \t]*include\b(.*)$", RegexOptions.CultureInvariant)]
    private static partial Regex IncludeDirectiveRegex();

    [GeneratedRegex(@"^(?:""([^""]+)""|<([^>]+)>)[ \t]*;?$", RegexOptions.CultureInvariant)]
    private static partial Regex IncludeLiteralRegex();

    [GeneratedRegex(@"^[+-]?[0-9]+$", RegexOptions.CultureInvariant)]
    private static partial Regex SignedIntRegex();

    public static WordList DecodeBadword(byte[] raw, string encoding = DefaultCharacterEncoding)
    {
        var enc = GetStrictEncoding(encoding);
        var rows = new List<string>();
        foreach (var physical in SplitLinesBytes(raw))
        {
            var trimmed = TrimBytes(physical.Span, StartupWhitespace);
            if (trimmed.Length == 0 || (trimmed.Length >= 2 && trimmed[0] == (byte)'/' && trimmed[1] == (byte)'/'))
            {
                continue;
            }
            var unquoted = TrimBytes(trimmed, [(byte)'"']);
            if (unquoted.Length > 0)
            {
                rows.Add(enc.GetString(unquoted));
            }
        }
        return new WordList(rows.ToArray());
    }

    public static CharacterTable DecodeGoodchar(byte[] raw, string encoding = DefaultCharacterEncoding)
    {
        var enc = GetStrictEncoding(encoding);
        var characters = new HashSet<string>(StringComparer.Ordinal);
        int dataLines = 0;
        int commentLines = 0;

        foreach (var physical in SplitLinesBytes(raw))
        {
            var trimmed = TrimBytes(physical.Span, StartupWhitespace);
            if (trimmed.Length >= 2 && trimmed[0] == (byte)'/' && trimmed[1] == (byte)'/')
            {
                commentLines++;
            }
            else if (trimmed.Length > 0)
            {
                var text = enc.GetString(trimmed);
                foreach (var rune in text.EnumerateRunes())
                {
                    characters.Add(rune.ToString());
                }
                dataLines++;
            }
        }

        return new CharacterTable(characters, dataLines, commentLines);
    }

    public static DecodedText DecodeText(byte[] raw, string? encoding = null)
    {
        if (raw.Length >= 4)
        {
            if (raw[0] == 0xff && raw[1] == 0xfe && raw[2] == 0x00 && raw[3] == 0x00)
            {
                return new DecodedText(
                    new UTF32Encoding(bigEndian: false, byteOrderMark: true, throwOnInvalidCharacters: true)
                        .GetString(raw, 4, raw.Length - 4),
                    "utf-32");
            }
            if (raw[0] == 0x00 && raw[1] == 0x00 && raw[2] == 0xfe && raw[3] == 0xff)
            {
                return new DecodedText(
                    new UTF32Encoding(bigEndian: true, byteOrderMark: true, throwOnInvalidCharacters: true)
                        .GetString(raw, 4, raw.Length - 4),
                    "utf-32");
            }
        }

        if (raw.Length >= 2)
        {
            if (raw[0] == 0xff && raw[1] == 0xfe)
            {
                return new DecodedText(
                    new UnicodeEncoding(bigEndian: false, byteOrderMark: true, throwOnInvalidBytes: true)
                        .GetString(raw, 2, raw.Length - 2),
                    "utf-16");
            }
            if (raw[0] == 0xfe && raw[1] == 0xff)
            {
                return new DecodedText(
                    new UnicodeEncoding(bigEndian: true, byteOrderMark: true, throwOnInvalidBytes: true)
                        .GetString(raw, 2, raw.Length - 2),
                    "utf-16");
            }
        }

        if (raw.Length >= 3 && raw[0] == 0xef && raw[1] == 0xbb && raw[2] == 0xbf)
        {
            return new DecodedText(
                new UTF8Encoding(encoderShouldEmitUTF8Identifier: true, throwOnInvalidBytes: true)
                    .GetString(raw, 3, raw.Length - 3),
                "utf-8-sig");
        }

        if (encoding != null)
        {
            return new DecodedText(GetStrictEncoding(encoding).GetString(raw), encoding);
        }

        if (IsAscii(raw))
        {
            return new DecodedText(AsciiStrict.GetString(raw), "ascii");
        }

        try
        {
            return new DecodedText(Gb18030Strict.GetString(raw), "gb18030");
        }
        catch (DecoderFallbackException)
        {
            return new DecodedText(Utf8Strict.GetString(raw), "utf-8");
        }
    }

    public static IReadOnlyList<(int Line, string Text)> ScriptLogicalLines(string text)
    {
        var normalized = text.Replace("\r\n", "\n", StringComparison.Ordinal)
            .Replace("\r", "\n", StringComparison.Ordinal);
        var physical = normalized.Split('\n');
        var logical = new List<string>(physical.Length);
        var lineNumbers = new List<int>(physical.Length);
        var pending = new StringBuilder();
        bool hasPending = false;

        for (int idx = 0; idx < physical.Length; idx++)
        {
            int lineNo = idx + 1;
            string line = physical[idx];
            if (!hasPending)
            {
                lineNumbers.Add(lineNo);
            }
            if (line.EndsWith('\\') && lineNo < physical.Length)
            {
                pending.Append(line, 0, line.Length - 1);
                hasPending = true;
            }
            else
            {
                pending.Append(line);
                logical.Add(pending.ToString());
                pending.Clear();
                hasPending = false;
            }
        }

        var masked = SourceLexer.MaskComments(string.Join('\n', logical)).Split('\n');
        var result = new List<(int Line, string Text)>(lineNumbers.Count);
        for (int i = 0; i < lineNumbers.Count; i++)
        {
            result.Add((lineNumbers[i], masked[i]));
        }
        return result;
    }

    public static ScriptSource LoadScript(string path, byte[] raw, string? encoding = null)
    {
        var decoded = DecodeText(raw, encoding);
        var includes = new List<ScriptInclude>();
        var baseDir = PosixDirname(path);

        foreach (var (lineNo, lineText) in ScriptLogicalLines(decoded.Text))
        {
            var match = IncludeDirectiveRegex().Match(lineText);
            if (!match.Success)
            {
                continue;
            }
            string operand = match.Groups[1].Value.Trim();
            var literal = IncludeLiteralRegex().Match(operand);
            string? candidate = null;
            if (literal.Success)
            {
                string name = (literal.Groups[1].Success ? literal.Groups[1].Value : literal.Groups[2].Value)
                    .Replace('\\', '/');
                if (!name.Contains(':') && !name.StartsWith('/'))
                {
                    string combined = string.IsNullOrEmpty(baseDir) ? name : $"{baseDir}/{name}";
                    if (TryNormalizePosixRelative(combined, out var normalized))
                    {
                        candidate = normalized;
                    }
                }
            }
            includes.Add(new ScriptInclude(lineNo, operand, candidate));
        }

        return new ScriptSource(decoded.Text, decoded.Encoding, includes.ToArray());
    }

    public static TextTable LoadTsv(byte[] raw, string? encoding = null)
    {
        var decoded = DecodeText(raw, encoding);
        var records = new List<TextTableRecord>();
        int start = 1;
        foreach (var row in ParseTsvString(decoded.Text, start))
        {
            records.Add(row);
        }
        return new TextTable(decoded.Text, decoded.Encoding, records.ToArray());
    }

    public static string? RefreshKind(string path, TextTable table)
    {
        if (table.Records.Length == 0)
        {
            return null;
        }
        string kind;
        if (path.StartsWith("server/area_refresh/", StringComparison.Ordinal))
        {
            kind = "npc-refresh";
        }
        else if (path.StartsWith("server/still_refresh/", StringComparison.Ordinal))
        {
            kind = "still-refresh";
        }
        else
        {
            return null;
        }

        var cells = table.Records[0].Cells;
        if (cells.Length < 8)
        {
            return null;
        }
        var header = cells.Take(8).Select(s => s.Trim()).ToArray();
        if (header[0] is "" or "刷新ID" &&
            header[1] is "别名" or "脚本别名" &&
            header[2] == "角色ID" &&
            header[6] == "数量" &&
            header[7] is "基准入口点" or "基准入口点入口")
        {
            return kind;
        }
        return null;
    }

    public static RefreshTextTable? AsRefresh(string path, TextTable table)
    {
        var kind = RefreshKind(path, table);
        if (kind == null)
        {
            return null;
        }

        var byId = new Dictionary<int, List<TextTableRecord>>();
        var unkeyed = new List<int>();

        for (int i = 1; i < table.Records.Length; i++)
        {
            var row = table.Records[i];
            if (!row.Cells.Any(c => !string.IsNullOrWhiteSpace(c)))
            {
                continue;
            }
            string key = row.Cells[0].Trim();
            if (SignedIntRegex().IsMatch(key) && int.TryParse(key, out int id))
            {
                if (!byId.TryGetValue(id, out var list))
                {
                    list = [];
                    byId[id] = list;
                }
                list.Add(row);
            }
            else
            {
                unkeyed.Add(row.FirstLine);
            }
        }

        var readonlyById = byId.ToDictionary(kv => kv.Key, kv => kv.Value.ToArray());
        return new RefreshTextTable(kind, table, readonlyById, unkeyed.ToArray());
    }

    public static RefreshTextTable LoadRefresh(string path, byte[] raw, string? encoding = null) =>
        AsRefresh(path, LoadTsv(raw, encoding))
        ?? throw new InvalidDataException($"no recognized named refresh header: {path}");

    public static TextResourceSummary ParseTextResource(string ns, string path, byte[] raw)
    {
        if (ns is not ("script" or "mb" or "dynamicmb" or "dynamicpack"))
        {
            throw new ArgumentException($"unknown text resource namespace: {ns}", nameof(ns));
        }

        string ext = Path.GetExtension(path).ToLowerInvariant();
        bool packagedClientScript = ns == "dynamicpack" && path.StartsWith("client/script/", StringComparison.Ordinal);

        if ((ns == "script" || packagedClientScript) && ext is ".h" or ".c")
        {
            var unit = LoadScript(path, raw);
            string kind = ext == ".h" ? "script-header" : "script-source";
            if (packagedClientScript)
            {
                kind = "client-" + kind;
            }
            int uncertain = unit.Includes.Count(i => i.Candidate == null);
            int nulCount = CountNul(unit.Text);
            return new TextResourceSummary(
                Kind: kind,
                Status: nulCount > 0 || uncertain > 0 ? "partial" : "parsed",
                Encoding: unit.Encoding,
                NulCount: nulCount,
                DirectIncludes: unit.Includes.Length,
                NonlocalOrNonliteralIncludes: uncertain);
        }

        if (ns != "script" && ext == ".txt")
        {
            var table = LoadTsv(raw);
            var refresh = AsRefresh(path, table);
            string kind = path == "index_list.txt"
                ? "table-index"
                : (table.Text.Contains('\t') ? "tsv" : "text-lines");

            var widths = table.Records
                .GroupBy(r => r.Cells.Length)
                .OrderBy(g => g.Key)
                .ToDictionary(g => g.Key, g => g.Count());

            int uncertain = 0;
            int? distinctIds = null;
            int[]? unkeyedLines = null;
            int? duplicateIds = null;

            if (refresh != null)
            {
                kind = refresh.Kind;
                uncertain = refresh.UnkeyedLines.Length;
                distinctIds = refresh.ById.Count;
                unkeyedLines = refresh.UnkeyedLines;
                duplicateIds = refresh.ById.Values.Count(m => m.Length > 1);
            }

            int nulCount = CountNul(table.Text);
            return new TextResourceSummary(
                Kind: kind,
                Status: nulCount > 0 || uncertain > 0 ? "partial" : "parsed",
                Encoding: table.Encoding,
                NulCount: nulCount,
                Records: table.Records.Length,
                RecordWidths: widths,
                DistinctIds: distinctIds,
                UnkeyedLines: unkeyedLines,
                DuplicateIds: duplicateIds);
        }

        if (ns == "script" && ext is ".dsp" or ".dsw" or ".vcproj")
        {
            var source = DecodeText(raw);
            int nulCount = CountNul(source.Text);
            return new TextResourceSummary(
                Kind: "project-text",
                Status: "partial",
                Encoding: source.Encoding,
                NulCount: nulCount);
        }

        return new TextResourceSummary(
            Kind: "unrecognized",
            Status: "raw",
            Bytes: raw.Length);
    }

    private static IEnumerable<TextTableRecord> ParseTsvString(string text, int start)
    {
        var records = new List<TextTableRecord>();
        var fields = new List<string>();
        var cell = new StringBuilder();
        bool inQuotes = false;
        bool fieldStarted = false;
        int line = 1;
        int firstLine = start;

        for (int i = 0; i < text.Length; i++)
        {
            char ch = text[i];
            if (inQuotes)
            {
                if (ch == '"')
                {
                    if (i + 1 < text.Length && text[i + 1] == '"')
                    {
                        cell.Append('"');
                        i++;
                    }
                    else
                    {
                        inQuotes = false;
                        if (i + 1 < text.Length && text[i + 1] is not ('\t' or '\r' or '\n'))
                        {
                            throw new InvalidDataException($"invalid TSV record at lines {firstLine}-{line}");
                        }
                    }
                }
                else
                {
                    if (ch == '\r')
                    {
                        if (i + 1 < text.Length && text[i + 1] == '\n') i++;
                        line++;
                        cell.Append('\n');
                    }
                    else
                    {
                        if (ch == '\n') line++;
                        cell.Append(ch);
                    }
                }
                continue;
            }

            if (ch == '"' && !fieldStarted)
            {
                inQuotes = true;
                fieldStarted = true;
                continue;
            }
            if (ch == '\t')
            {
                fields.Add(cell.ToString());
                cell.Clear();
                fieldStarted = false;
                continue;
            }
            if (ch is '\r' or '\n')
            {
                if (ch == '\r' && i + 1 < text.Length && text[i + 1] == '\n') i++;
                fields.Add(cell.ToString());
                cell.Clear();
                records.Add(new TextTableRecord(firstLine, line, fields.ToArray()));
                fields.Clear();
                fieldStarted = false;
                line++;
                firstLine = line;
                continue;
            }

            cell.Append(ch);
            fieldStarted = true;
        }

        if (inQuotes)
        {
            throw new InvalidDataException($"invalid TSV record at lines {firstLine}-{line}");
        }
        if (fieldStarted || fields.Count > 0 || cell.Length > 0)
        {
            fields.Add(cell.ToString());
            records.Add(new TextTableRecord(firstLine, line, fields.ToArray()));
        }

        return records;
    }

    private static Encoding GetStrictEncoding(string name)
    {
        if (name.Equals("GBK", StringComparison.OrdinalIgnoreCase) || name.Equals("cp936", StringComparison.OrdinalIgnoreCase))
        {
            return GbkStrict;
        }
        if (name.Equals("gb18030", StringComparison.OrdinalIgnoreCase))
        {
            return Gb18030Strict;
        }
        if (name.Equals("utf-8", StringComparison.OrdinalIgnoreCase) || name.Equals("utf8", StringComparison.OrdinalIgnoreCase))
        {
            return Utf8Strict;
        }
        if (name.Equals("ascii", StringComparison.OrdinalIgnoreCase))
        {
            return AsciiStrict;
        }
        return CodePagesEncodingProvider.Instance.GetEncoding(name, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)
            ?? Encoding.GetEncoding(name, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback);
    }

    private static bool IsAscii(byte[] raw)
    {
        foreach (byte b in raw)
        {
            if (b > 0x7f) return false;
        }
        return true;
    }

    private static int CountNul(string text)
    {
        int count = 0;
        foreach (char c in text)
        {
            if (c == '\0') count++;
        }
        return count;
    }

    private static IEnumerable<ReadOnlyMemory<byte>> SplitLinesBytes(byte[] raw)
    {
        int start = 0;
        for (int i = 0; i < raw.Length; i++)
        {
            if (raw[i] == (byte)'\n')
            {
                yield return raw.AsMemory(start, i - start);
                start = i + 1;
            }
        }
        if (start <= raw.Length)
        {
            yield return raw.AsMemory(start, raw.Length - start);
        }
    }

    private static ReadOnlySpan<byte> TrimBytes(ReadOnlySpan<byte> span, byte[] chars)
    {
        int start = 0;
        int end = span.Length - 1;
        while (start <= end && Array.IndexOf(chars, span[start]) >= 0) start++;
        while (end >= start && Array.IndexOf(chars, span[end]) >= 0) end--;
        return start > end ? ReadOnlySpan<byte>.Empty : span.Slice(start, end - start + 1);
    }

    private static string PosixDirname(string path)
    {
        var normalized = path.Replace('\\', '/');
        int idx = normalized.LastIndexOf('/');
        return idx < 0 ? "" : normalized[..idx];
    }

    private static bool TryNormalizePosixRelative(string combined, out string normalized)
    {
        var stack = new List<string>();
        foreach (var part in combined.Split('/', StringSplitOptions.RemoveEmptyEntries))
        {
            if (part == ".") continue;
            if (part == "..")
            {
                if (stack.Count == 0)
                {
                    normalized = "";
                    return false;
                }
                stack.RemoveAt(stack.Count - 1);
                continue;
            }
            stack.Add(part);
        }
        normalized = string.Join('/', stack);
        return stack.Count > 0;
    }
}
