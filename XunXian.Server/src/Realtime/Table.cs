using System.Globalization;
using System.Text;

namespace Server;

public sealed class KeyIndex
{
    private static readonly UTF8Encoding Utf8 = new(false, true);
    private readonly Dictionary<int, bool> unique = new();

    public bool Unique(int key) => unique.GetValueOrDefault(key);
    internal bool Duplicate(int key) => unique.TryGetValue(key, out bool single) && !single;
    private void Insert(int key, byte[]? _) => unique[key] = !unique.ContainsKey(key);

    public static KeyIndex FromEnvironment()
    {
        if (Environment.GetEnvironmentVariable("XX_ENTRY_TABLE") is string path)
            return Load(path, 0, 0);
        return Environment.GetEnvironmentVariable("XX_RESOURCE_ROOT") is string root
            ? Registered(root, 23) : new KeyIndex();
    }

    public static KeyIndex Load(string path, int column, int first) => Parse(File.ReadAllBytes(path), column, first);

    internal static KeyIndex Parse(byte[] data, int column, int first)
    {
        var index = new KeyIndex();
        Scan(data, column, first, null, index.Insert);
        return index;
    }

    public static KeyIndex Registered(string root, int id)
    {
        var index = new KeyIndex();
        ScanRegistered(root, id, null, index.Insert);
        return index;
    }

    public static byte[]? RegisteredField(string root, int id, int key, int column)
    {
        bool seen = false;
        byte[]? result = null;
        ScanRegistered(root, id, column, (current, value) =>
        {
            if (current != key) return;
            result = seen ? null : value;
            seen = true;
        });
        return result;
    }

    internal static int? Decimal(string text) => !text.Contains('\0') &&
        int.TryParse(text.Trim(), NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out int value)
        ? value : null;

    private static void ScanRegistered(string root, int id, int? target, Action<int, byte[]?> visit)
    {
        var catalog = ResourceCatalog.Read(root);
        var table = catalog.SingleRegistration(id);
        foreach (var member in table.Members)
            Scan(catalog.ReadMember(member), table.KeyColumn, table.FirstRecord, target, visit);
    }

    internal static void Scan(byte[] data, int column, int first, int? target, Action<int, byte[]?>? visit,
        int? inspectKey = null, Action<int, byte[]?, byte[]?, Encoding>? inspect = null,
        Action<int, int?, string[]>? readRow = null)
    {
        // Latin-1 is a reversible byte mapping for unmarked TSV, including GB18030 cells.
        Encoding encoding = Encoding.Latin1;
        Encoding source = encoding;
        string text;
        try
        {
            if (data is [0xff, 0xfe, ..] or [0xfe, 0xff, ..])
            {
                encoding = Utf8;
                source = new UnicodeEncoding(data[0] == 0xfe, false, true);
                text = source.GetString(data, 2, data.Length - 2);
            }
            else if (data is [0xef, 0xbb, 0xbf, ..])
            {
                encoding = Utf8;
                source = Utf8;
                text = Utf8.GetString(data, 3, data.Length - 3);
            }
            else text = encoding.GetString(data);
        }
        catch (DecoderFallbackException ex) { throw new InvalidDataException("invalid table encoding", ex); }

        // Keep byte offsets and raw field queries intact. Choose one codec per unmarked member.
        Encoding? rowCodec = null;
        if ((readRow != null || inspect != null) && encoding == Encoding.Latin1)
        {
            try { Utf8.GetCharCount(data); rowCodec = Utf8; }
            catch (DecoderFallbackException)
            {
                rowCodec = CodePagesEncodingProvider.Instance.GetEncoding(54936,
                    EncoderFallback.ExceptionFallback,DecoderFallback.ExceptionFallback)!;
            }
        }
        List<string>? cells = readRow == null ? null : new();
        int pos = 0, record = 0, col = 0, physicalLine = 1;
        int start = 0, length = 0;
        int? key = null;
        byte[]? value = null;
        while (pos < text.Length || col != 0)
        {
            int begin = pos;
            bool quoted = pos < text.Length && text[pos] == '"';
            var cell = Field(text, ref pos, quoted);
            // Python csv.reader.line_num reports the last physical line, including quoted newlines.
            if (quoted && readRow != null)
                for (int i = 0; i < cell.Length; i++)
                {
                    if (cell[i] == '\r' && i + 1 < cell.Length && cell[i + 1] == '\n') i++;
                    if (cell[i] is '\r' or '\n') physicalLine++;
                }
            if (record >= first)
            {
                if (cells != null)
                {
                    string field = cell.ToString();
                    if (rowCodec != null && !System.Text.Ascii.IsValid(cell))
                        field = rowCodec.GetString(encoding.GetBytes(field));
                    cells.Add(quoted ? field.Replace("\"\"", "\"") : field);
                }
                if (col == column)
                {
                    string digits = cell.ToString();
                    if (encoding == Encoding.Latin1 && !System.Text.Ascii.IsValid(cell))
                        digits = Encoding.UTF8.GetString(encoding.GetBytes(digits));
                    key = Decimal(digits);
                }
                if (col == target)
                {
                    start = begin;
                    length = pos - begin;
                    string raw = cell.ToString();
                    value = encoding.GetBytes(quoted ? raw.Replace("\"\"", "\"") : raw);
                }
            }
            if (pos < text.Length && text[pos] == '\t') col++;
            else
            {
                if (pos < text.Length && text[pos] is not ('\r' or '\n'))
                    throw new InvalidDataException("text after closing quote");
                if (cells is { Count: > 0 })
                {
                    if (col != 0 || pos != begin) readRow!(physicalLine, key, cells.ToArray());
                    cells.Clear();
                }
                if (key.HasValue)
                {
                    visit?.Invoke(key.Value, value);
                    // Strict BOM decoding and Latin-1 both round-trip the original TSV token.
                    if (key == inspectKey)
                        inspect?.Invoke(record + 1, value, value is null ? null : source.GetBytes(text.Substring(start, length)), rowCodec ?? encoding);
                }
                key = null;
                value = null;
                if (pos + 1 < text.Length && text[pos] == '\r' && text[pos + 1] == '\n') pos++;
                record++;
                physicalLine++;
                col = 0;
            }
            pos++;
        }
    }

    private static ReadOnlySpan<char> Field(string text, ref int pos, bool quoted)
    {
        if (!quoted)
        {
            int start = pos;
            while (pos < text.Length && text[pos] is not ('\t' or '\r' or '\n')) pos++;
            return text.AsSpan(start, pos - start);
        }
        int begin = ++pos;
        while (pos < text.Length)
        {
            if (text[pos++] != '"') continue;
            if (pos == text.Length || text[pos] != '"') return text.AsSpan(begin, pos - begin - 1);
            pos++;
        }
        throw new InvalidDataException("unterminated quoted field");
    }
}
