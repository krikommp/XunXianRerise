using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;

namespace XunXian.Resources.Tables;

public sealed record TsvRow(int RecordIndex, int EndLine, string[] Fields);

public sealed record ResourceProvenance(
    string Path,
    string Source,
    string Location,
    int? RootBlock,
    int SizeBytes,
    string Sha256);

public sealed record ResourceBlob(
    string Path,
    string Source,
    string Location,
    byte[] Data,
    int? RootBlock = null)
{
    public ResourceProvenance Provenance() =>
        new(Path, Source, Location, RootBlock, Data.Length,
            Convert.ToHexStringLower(SHA256.HashData(Data)));
}

public sealed class MissingResourceException : FileNotFoundException
{
    public string DiskPath { get; }
    public string? PackPath { get; }

    public MissingResourceException(string path, string diskPath, string? packPath)
        : base(path)
    {
        DiskPath = diskPath;
        PackPath = packPath;
    }
}

public static partial class TableReader
{
    public const string IndexFile = "index_list.txt";

    private static readonly Encoding Gb18030Strict = CodePagesEncodingProvider.Instance.GetEncoding(
        54936, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)!;

    [GeneratedRegex(@"^[+-]?[0-9]+$", RegexOptions.CultureInvariant)]
    private static partial Regex IntegerFullRegex();

    [GeneratedRegex(@"^[+-]?[0-9]+", RegexOptions.CultureInvariant)]
    private static partial Regex IntegerPrefixRegex();

    [GeneratedRegex(@"^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?$", RegexOptions.CultureInvariant)]
    private static partial Regex RealFullRegex();

    public static bool IsInteger(string raw) => IntegerFullRegex().IsMatch(raw.Trim());

    public static int? TryMatchLeadingInteger(string raw)
    {
        var match = IntegerPrefixRegex().Match(raw);
        return match.Success ? ParseInt(match.Value) : null;
    }

    public static string ResourcePath(string path)
    {
        ArgumentNullException.ThrowIfNull(path);
        var normalized = path.Replace('\\', '/');
        foreach (var part in normalized.Split('/'))
        {
            if (part is "" or "." or ".." || part.Contains(':') || part.Contains('\0'))
            {
                throw new ArgumentException($"invalid mount-relative path: {path}", nameof(path));
            }
        }
        return normalized;
    }

    public static int ParseInt(string raw)
    {
        var token = raw.Trim();
        if (!IntegerFullRegex().IsMatch(token))
        {
            throw new FormatException($"expected decimal integer, got '{raw}'");
        }
        if (!int.TryParse(token, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out int value))
        {
            throw new OverflowException($"integer outside signed 32-bit range: '{raw}'");
        }
        return value;
    }

    public static float ParseFloat(string raw)
    {
        var token = raw.Trim();
        if (!RealFullRegex().IsMatch(token))
        {
            throw new FormatException($"expected decimal float, got '{raw}'");
        }
        if (!double.TryParse(token, NumberStyles.Float, CultureInfo.InvariantCulture, out double parsed))
        {
            throw new OverflowException($"float outside binary32 range: '{raw}'");
        }
        float value = (float)parsed;
        if (!float.IsFinite(value))
        {
            throw new OverflowException($"float outside finite binary32 range: '{raw}'");
        }
        return value;
    }

    public static object? TypedValue(string? raw, int typeCode)
    {
        if (string.IsNullOrEmpty(raw))
        {
            return raw;
        }
        return typeCode switch
        {
            0 => ParseInt(raw),
            2 => ParseFloat(raw),
            >= 4 => raw.Split('*').Select(item => TypedValue(item, typeCode - 4)).ToArray(),
            _ => raw
        };
    }

    public static int[] ParseIntArray(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw)) return [];
        var val = TypedValue(raw, 4);
        if (val is int[] ints) return ints;
        if (val is object?[] objs) return objs.Select(o => Convert.ToInt32(o)).ToArray();
        return [];
    }

    public static string DecodeTableText(byte[] data, string defaultEncoding = "gb18030")
    {
        if (data.Length >= 2 && data[0] == 0xff && data[1] == 0xfe)
        {
            return new UnicodeEncoding(bigEndian: false, byteOrderMark: true, throwOnInvalidBytes: true)
                .GetString(data, 2, data.Length - 2);
        }
        if (data.Length >= 2 && data[0] == 0xfe && data[1] == 0xff)
        {
            return new UnicodeEncoding(bigEndian: true, byteOrderMark: true, throwOnInvalidBytes: true)
                .GetString(data, 2, data.Length - 2);
        }
        if (data.Length >= 3 && data[0] == 0xef && data[1] == 0xbb && data[2] == 0xbf)
        {
            return new UTF8Encoding(encoderShouldEmitUTF8Identifier: true, throwOnInvalidBytes: true)
                .GetString(data, 3, data.Length - 3);
        }
        return ResolveEncoding(defaultEncoding).GetString(data);
    }

    public static IReadOnlyList<TsvRow> ReadTsvRows(byte[] data, string defaultEncoding = "gb18030")
    {
        var text = DecodeTableText(data, defaultEncoding);
        var rows = new List<TsvRow>();
        var fields = new List<string>();
        var cell = new StringBuilder();
        bool inQuotes = false;
        bool fieldStarted = false;
        int line = 1;
        int record = 0;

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
                        // strict=True: only delimiter or newline may follow closing quote
                        if (i + 1 < text.Length && text[i + 1] is not ('\t' or '\r' or '\n'))
                        {
                            throw new InvalidDataException($"unexpected character after closing quote at line {line}");
                        }
                    }
                }
                else
                {
                    if (ch == '\r')
                    {
                        if (i + 1 < text.Length && text[i + 1] == '\n')
                        {
                            i++;
                        }
                        line++;
                        cell.Append('\n');
                    }
                    else
                    {
                        if (ch == '\n')
                        {
                            line++;
                        }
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

            if (ch == '\r' || ch == '\n')
            {
                if (ch == '\r' && i + 1 < text.Length && text[i + 1] == '\n')
                {
                    i++;
                }
                fields.Add(cell.ToString());
                cell.Clear();
                rows.Add(new TsvRow(record++, line, fields.ToArray()));
                fields.Clear();
                fieldStarted = false;
                line++;
                continue;
            }

            cell.Append(ch);
            fieldStarted = true;
        }

        if (inQuotes)
        {
            throw new InvalidDataException($"unterminated quoted field at line {line}");
        }

        if (fieldStarted || fields.Count > 0 || cell.Length > 0)
        {
            fields.Add(cell.ToString());
            rows.Add(new TsvRow(record, line, fields.ToArray()));
        }

        return rows;
    }

    private static Encoding ResolveEncoding(string name)
    {
        if (name.Equals("gb18030", StringComparison.OrdinalIgnoreCase))
        {
            return Gb18030Strict;
        }
        if (name.Equals("utf-8", StringComparison.OrdinalIgnoreCase) || name.Equals("utf8", StringComparison.OrdinalIgnoreCase))
        {
            return new UTF8Encoding(false, true);
        }
        if (name.Equals("ascii", StringComparison.OrdinalIgnoreCase))
        {
            return Encoding.GetEncoding("us-ascii", EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback);
        }
        return CodePagesEncodingProvider.Instance.GetEncoding(name, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback)
            ?? Encoding.GetEncoding(name, EncoderFallback.ExceptionFallback, DecoderFallback.ExceptionFallback);
    }
}
