using System.Text;
using Server;

namespace XunXian.Resources.Tables;

public sealed class TableLoadException(string code, string detail) : InvalidOperationException(detail)
{
    public string Code { get; } = code;
}

public sealed class MissingTableException(int tableId) : KeyNotFoundException($"Missing table {tableId}")
{
    public int TableId { get; } = tableId;
}

public sealed class MissingRowException(string message) : KeyNotFoundException(message);

public sealed class AmbiguousRowException(int tableId, int key)
    : KeyNotFoundException($"Ambiguous row ({tableId}, {key})")
{
    public int TableId { get; } = tableId;
    public int Key { get; } = key;
}

public sealed class TableReferenceException(string code, string detail) : InvalidOperationException(detail)
{
    public string Code { get; } = code;
}

public sealed class TableMount
{
    private readonly string root;
    private readonly string? packPath;
    private DpkDirectory? pack;

    public TableMount(string looseRoot, string? packPath = null)
    {
        root = Path.GetFullPath(looseRoot);
        this.packPath = packPath == null ? null : Path.GetFullPath(packPath);
    }

    public ResourceBlob Read(string relativePath)
    {
        var normalized = TableReader.ResourcePath(relativePath);
        var fullTarget = Path.GetFullPath(Path.Combine(root, normalized.Replace('/', Path.DirectorySeparatorChar)));
        if (!IsWithinRoot(root, fullTarget))
        {
            throw new ArgumentException($"loose resource outside mount: {relativePath}", nameof(relativePath));
        }

        if (File.Exists(fullTarget))
        {
            return new ResourceBlob(normalized, "disk", fullTarget, File.ReadAllBytes(fullTarget));
        }

        if (packPath == null)
        {
            throw new MissingResourceException(normalized, fullTarget, null);
        }

        pack ??= new DpkDirectory(packPath);
        if (!pack.Entries.TryGetValue(normalized, out int block))
        {
            throw new MissingResourceException(normalized, fullTarget, packPath);
        }

        return new ResourceBlob(normalized, "pack", packPath, pack.ReadBlock(block), block);
    }

    private static bool IsWithinRoot(string baseDir, string candidate)
    {
        var baseWithSep = baseDir.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
            + Path.DirectorySeparatorChar;
        return candidate.StartsWith(baseWithSep, StringComparison.OrdinalIgnoreCase);
    }
}

public sealed record TableRegistration(
    int TableId,
    int Line,
    string[] Cells,
    int? SourceOrdinal = null,
    int? LineStart = null)
{
    public int Side => TableReader.ParseInt(Cells[5]);

    public string[] DeclaredPaths => Cells[2].Split('*').Select(stem => stem + ".txt").ToArray();

    public string[] Paths => DeclaredPaths.Select(name => TableReader.ResourcePath(name.TrimStart('/'))).ToArray();

    public int KeyColumn => TableReader.ParseInt(Cells[3]);

    public int FirstRecord => TableReader.ParseInt(Cells[4]);

    public string[] TypeTokens
    {
        get
        {
            var declaration = Cells[6].Trim();
            return declaration.Length == 0
                ? []
                : declaration.Split('*').Select(t => t.Trim()).ToArray();
        }
    }

    public int[] Types
    {
        get
        {
            var tokens = TypeTokens;
            var codes = new int[tokens.Length];
            for (int i = 0; i < tokens.Length; i++)
            {
                codes[i] = TableReader.TryMatchLeadingInteger(tokens[i])
                    ?? throw new FormatException($"column type has no decimal prefix: '{tokens[i]}'");
            }
            return codes;
        }
    }
}

public sealed class TableCatalog
{
    public ResourceProvenance Index { get; }
    public IReadOnlyDictionary<int, TableRegistration> Registrations { get; }

    private TableCatalog(ResourceProvenance index, Dictionary<int, TableRegistration> registrations)
    {
        Index = index;
        Registrations = registrations;
    }

    public static TableCatalog Read(Func<string, ResourceBlob> read)
    {
        ArgumentNullException.ThrowIfNull(read);
        var indexBlob = read(TableReader.IndexFile);
        var registrations = new Dictionary<int, TableRegistration>();
        int lineStart = 1;

        foreach (var row in TableReader.ReadTsvRows(indexBlob.Data))
        {
            int start = lineStart;
            lineStart = row.EndLine + 1;
            if (row.RecordIndex == 0 || !row.Fields.Any(f => f.Length > 0))
            {
                continue;
            }
            if (row.Fields.Length < 7)
            {
                throw new TableLoadException("invalid_index", $"registration on index line {row.EndLine} is too short");
            }
            int tableId = TableReader.ParseInt(row.Fields[1]);
            if (tableId <= 0 || registrations.ContainsKey(tableId))
            {
                throw new TableLoadException("invalid_index", $"invalid or duplicate table ID {tableId}");
            }
            registrations[tableId] = new TableRegistration(tableId, row.EndLine, row.Fields, row.RecordIndex, start);
        }

        return new TableCatalog(indexBlob.Provenance(), registrations);
    }
}

public sealed record LoadedTableRow(string Path, int Line, string[] Cells);

public sealed record SourceTableRecord(
    string Kind,
    int MemberOrder,
    string Path,
    int RecordIndex,
    int LineStart,
    int LineEnd,
    string[] Fields);

public sealed class LoadedTable
{
    public TableRegistration Registration { get; }
    public IReadOnlyList<ResourceProvenance> Members { get; }
    public IReadOnlyDictionary<int, LoadedTableRow> ByKey { get; }
    public IReadOnlyList<LoadedTableRow> Records { get; }
    public IReadOnlySet<int> AmbiguousKeys { get; }
    public int InvalidKeys { get; }
    public IReadOnlyList<int> ColumnTypes { get; }

    internal LoadedTable(
        TableRegistration registration,
        IReadOnlyList<ResourceProvenance> members,
        IReadOnlyDictionary<int, LoadedTableRow> byKey,
        IReadOnlyList<LoadedTableRow> records,
        IReadOnlySet<int> ambiguousKeys,
        int invalidKeys,
        IReadOnlyList<int> columnTypes)
    {
        Registration = registration;
        Members = members;
        ByKey = byKey;
        Records = records;
        AmbiguousKeys = ambiguousKeys;
        InvalidKeys = invalidKeys;
        ColumnTypes = columnTypes;
    }

    public LoadedTableRow Row(int key)
    {
        if (Registration.KeyColumn == -1)
        {
            throw new MissingRowException($"table {Registration.TableId} uses ordinal lookup; use RowAt()");
        }
        if (AmbiguousKeys.Contains(key))
        {
            throw new AmbiguousRowException(Registration.TableId, key);
        }
        if (!ByKey.TryGetValue(key, out var row))
        {
            throw new MissingRowException($"Missing row ({Registration.TableId}, {key})");
        }
        return row;
    }

    public LoadedTableRow RowAt(int ordinal)
    {
        if ((uint)ordinal < (uint)Records.Count)
        {
            return Records[ordinal];
        }
        throw new MissingRowException($"Missing ordinal ({Registration.TableId}, {ordinal})");
    }

    public int TypeCode(int column) =>
        ColumnTypes.Count > 0 ? ColumnTypes[Math.Min(column, ColumnTypes.Count - 1)] : 3;

    public (string? Raw, int TypeCode) Cell(int key, int column)
    {
        if (column < 0)
        {
            throw new ArgumentOutOfRangeException(nameof(column), $"negative table column: {column}");
        }
        var row = Row(key);
        string? raw = column < row.Cells.Length ? row.Cells[column] : null;
        return (raw, TypeCode(column));
    }
}

public sealed record CellInspectionExample(string Path, int Line, int Column, int TypeCode, string RawPrefix);

public sealed record CellInspectionReport(IReadOnlyDictionary<int, int> ErrorCounts, CellInspectionExample? FirstExample);

public static class TableLoader
{
    public static int? TryExtractRowKey(LoadedTableRow row, int keyColumn)
    {
        if (keyColumn < 0 || keyColumn >= row.Cells.Length)
        {
            return null;
        }
        var token = row.Cells[keyColumn].Trim();
        if (!TableReader.IsInteger(token))
        {
            return null;
        }
        try
        {
            return TableReader.ParseInt(token);
        }
        catch (OverflowException)
        {
            return null;
        }
    }

    public static LoadedTable LoadTable(
        TableRegistration registration,
        Func<string, ResourceBlob> read,
        IList<string>? missingMembers = null,
        IList<SourceTableRecord>? sourceRecords = null)
    {
        ArgumentNullException.ThrowIfNull(registration);
        ArgumentNullException.ThrowIfNull(read);

        if (registration.Side is not (0 or 1))
        {
            throw new TableLoadException("filtered_side", $"table {registration.TableId} side={registration.Side}");
        }

        int keyColumn, firstRecord;
        int[] types;
        string[] paths;
        try
        {
            keyColumn = registration.KeyColumn;
            firstRecord = registration.FirstRecord;
            types = registration.Types;
            paths = registration.Paths;
        }
        catch (Exception ex) when (ex is ArgumentException or FormatException or OverflowException)
        {
            throw new TableLoadException("unsupported_registration", ex.Message);
        }

        if (keyColumn < -1 || firstRecord < 0 || types.Any(c => c is < 0 or > 7))
        {
            throw new TableLoadException("unsupported_registration", $"table {registration.TableId}");
        }
        if (registration.Cells.Length > 7 && !string.IsNullOrWhiteSpace(registration.Cells[7]))
        {
            throw new TableLoadException("unsupported_server_projection",
                $"table {registration.TableId}: {registration.Cells[7]}");
        }

        var members = new List<ResourceProvenance>();
        var records = new List<LoadedTableRow>();
        var byKey = new Dictionary<int, LoadedTableRow>();
        var ambiguous = new HashSet<int>();
        int invalid = 0;

        for (int memberOrder = 0; memberOrder < paths.Length; memberOrder++)
        {
            var path = paths[memberOrder];
            ResourceBlob member;
            try
            {
                member = read(path);
            }
            catch (FileNotFoundException)
            {
                if (missingMembers == null)
                {
                    throw new TableLoadException("missing_member", path);
                }
                missingMembers.Add(path);
                continue;
            }
            catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException or FormatException)
            {
                throw new TableLoadException("invalid_member", $"{path}: {ex.Message}");
            }

            members.Add(member.Provenance());

            try
            {
                int lineStart = 1;
                foreach (var row in TableReader.ReadTsvRows(member.Data))
                {
                    string kind = row.RecordIndex < firstRecord
                        ? "prefix"
                        : (row.Fields.Any(f => f.Length > 0) ? "row" : "blank");
                    sourceRecords?.Add(new SourceTableRecord(
                        kind, memberOrder, path, row.RecordIndex, lineStart, row.EndLine, row.Fields));
                    lineStart = row.EndLine + 1;
                    if (kind != "row")
                    {
                        continue;
                    }
                    var loadedRow = new LoadedTableRow(path, row.EndLine, row.Fields);
                    records.Add(loadedRow);
                    if (keyColumn == -1)
                    {
                        continue;
                    }
                    int? key = TryExtractRowKey(loadedRow, keyColumn);
                    if (key == null)
                    {
                        invalid++;
                        continue;
                    }
                    if (byKey.ContainsKey(key.Value))
                    {
                        ambiguous.Add(key.Value);
                    }
                    byKey[key.Value] = loadedRow;
                }
            }
            catch (DecoderFallbackException ex)
            {
                throw new TableLoadException("text_decode", $"{path}: {ex.Message}");
            }
            catch (InvalidDataException ex)
            {
                throw new TableLoadException("invalid_tsv", $"{path}: {ex.Message}");
            }
        }

        return new LoadedTable(registration, members, byKey, records, ambiguous, invalid, types);
    }

    public static CellInspectionReport InspectCells(LoadedTable table)
    {
        ArgumentNullException.ThrowIfNull(table);
        var counts = new Dictionary<int, int>();
        CellInspectionExample? example = null;

        foreach (var row in table.Records)
        {
            for (int column = 0; column < row.Cells.Length; column++)
            {
                string raw = row.Cells[column];
                int code = table.TypeCode(column);
                if (raw.Length == 0 || code is not (0 or 2 or 4 or 6))
                {
                    continue;
                }
                try
                {
                    _ = TableReader.TypedValue(raw, code);
                }
                catch (Exception ex) when (ex is FormatException or OverflowException or InvalidDataException)
                {
                    counts[code] = counts.GetValueOrDefault(code) + 1;
                    example ??= new CellInspectionExample(
                        row.Path, row.Line, column, code, raw.Length <= 70 ? raw : raw[..70]);
                }
            }
        }

        return new CellInspectionReport(counts, example);
    }
}

public sealed class TableManager
{
    public ResourceProvenance Index { get; }
    public IReadOnlyDictionary<int, LoadedTable> Tables { get; }

    private TableManager(ResourceProvenance index, Dictionary<int, LoadedTable> tables)
    {
        Index = index;
        Tables = tables;
    }

    internal static TableManager FromTables(ResourceProvenance index, Dictionary<int, LoadedTable> tables) =>
        new(index, tables);

    public static TableManager Load(Func<string, ResourceBlob> read, IEnumerable<int> tableIds)
    {
        ArgumentNullException.ThrowIfNull(read);
        ArgumentNullException.ThrowIfNull(tableIds);

        var cache = new Dictionary<string, ResourceBlob>(StringComparer.Ordinal);
        ResourceBlob ReadOnce(string path)
        {
            if (!cache.TryGetValue(path, out var blob))
            {
                blob = read(path);
                cache[path] = blob;
            }
            return blob;
        }

        var catalog = TableCatalog.Read(ReadOnce);
        var selected = new Dictionary<int, LoadedTable>();
        foreach (int tableId in tableIds.Distinct())
        {
            if (!catalog.Registrations.TryGetValue(tableId, out var registration))
            {
                throw new MissingTableException(tableId);
            }
            selected[tableId] = TableLoader.LoadTable(registration, ReadOnce);
        }

        return new TableManager(catalog.Index, selected);
    }

    public LoadedTable Table(int tableId) =>
        Tables.TryGetValue(tableId, out var table) ? table : throw new MissingTableException(tableId);

    public string? Raw(int tableId, int key, int column) => Table(tableId).Cell(key, column).Raw;

    public object? Value(int tableId, int key, int column)
    {
        var (raw, code) = Table(tableId).Cell(key, column);
        return TableReader.TypedValue(raw, code);
    }

    public (int ReferenceKey, LoadedTableRow Row) FollowArray(
        int sourceTable, int key, int column, int ordinal, int targetTable)
    {
        var (raw, code) = Table(sourceTable).Cell(key, column);
        if (code != 4 || string.IsNullOrEmpty(raw))
        {
            throw new TableReferenceException("invalid_reference", $"table {sourceTable} row {key} column {column}");
        }

        var entries = raw.Split('*');
        if ((uint)ordinal >= (uint)entries.Length)
        {
            throw new TableReferenceException("ordinal_out_of_range",
                $"array index {ordinal}, size {entries.Length}");
        }

        int reference;
        try
        {
            reference = TableReader.ParseInt(entries[ordinal]);
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            throw new TableReferenceException("invalid_reference", ex.Message);
        }

        if (reference <= 0)
        {
            throw new TableReferenceException("invalid_reference", $"row reference must be positive: {reference}");
        }

        return (reference, Table(targetTable).Row(reference));
    }
}
