using System.Text;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;

namespace Server;

public sealed record Registration(int Row, int? Id, int KeyColumn, int FirstRecord, string[] Members,
    string Status, string RawHex)
{
    internal string TypeDeclaration { get; init; } = string.Empty;
}

public sealed record FieldSource(string File, int Row, int Column, string? RawHex, string? ValueHex);
public sealed record FieldResult(string Status, IReadOnlyList<FieldSource> Matches, string? ErrorFile = null,
    string? Detail = null)
{
    [System.Text.Json.Serialization.JsonIgnore]
    internal string? Text { get; init; }
    internal int? Integer => Text == null ? null : KeyIndex.Decimal(Text);
    internal int[]? IntegerList
    {
        get
        {
            if (Text == null) return null;
            var values = Text.Split('*').Select(KeyIndex.Decimal).ToArray();
            return values.Any(v => !v.HasValue) ? null : values.Select(v => v.GetValueOrDefault()).ToArray();
        }
    }
}

public sealed class ResourceCatalog
{
    private static readonly UTF8Encoding Utf8 = new(false, true);
    private readonly Func<string, ResourceBlob> read;
    private readonly Func<IEnumerable<string>> names;
    private readonly ResourceBlob index;
    public string FileName { get; }
    internal byte[] ReadMember(string member) => ReadBlob(member).Data;
    internal ResourceBlob ReadBlob(string member)
    {
        string path = TableReader.ResourcePath(member);
        return path == TableReader.IndexFile ? index : read(path);
    }
    internal IEnumerable<string> Names() => names();
    public IReadOnlyList<Registration> Rows { get; }

    private ResourceCatalog(Func<string, ResourceBlob> read, Func<IEnumerable<string>> names)
    {
        this.read = read;
        this.names = names;
        index = read(TableReader.IndexFile);
        FileName = index.Location;
        var rows = new List<Registration>();
        // Labels can be legacy-encoded. Decode only the fields used by the registration.
        string[] lines = Encoding.Latin1.GetString(index.Data).Split('\n');
        for (int i = 1; i < lines.Length; i++)
        {
            string line = lines[i].TrimEnd('\r');
            if (line.Length == 0) continue;
            string[] fields = line.Split('\t');
            string? Field(int index)
            {
                if (index >= fields.Length) return null;
                try { return Utf8.GetString(Encoding.Latin1.GetBytes(fields[index])).Trim(); }
                catch (DecoderFallbackException) { return null; }
            }
            int? id = KeyIndex.Decimal(Field(1) ?? "");
            int column = KeyIndex.Decimal(Field(3) ?? "") ?? -1;
            int first = KeyIndex.Decimal(Field(4) ?? "") ?? -1;
            string[] stems = (Field(2) ?? "").Split('*').Select(s => s.Trim().TrimStart('/')).ToArray();
            bool valid = id.HasValue && column >= 0 && first >= 0 && Field(5) is "0" or "1" &&
                Field(6) != null && Field(7) is not { Length: > 0 } && stems.All(s => s.Length > 0);
            rows.Add(new(i + 1, id, column, first, stems.Where(s => s.Length > 0).Select(s => s + ".txt").ToArray(),
                valid ? "ok" : "unsupported_format", Convert.ToHexString(Encoding.Latin1.GetBytes(line))) { TypeDeclaration = Field(6) ?? string.Empty });
        }
        Rows = rows;
    }

    public static ResourceCatalog Read(string root)
    {
        root = Path.GetFullPath(root);
        if (File.Exists(root))
        {
            var archive = new DpkDirectory(root);
            return new(member => archive.Entries.TryGetValue(member, out int block)
                ? new(member, "pack", root, archive.ReadBlock(block), block)
                : throw new FileNotFoundException("missing DPK entry", member), () => archive.Entries.Keys);
        }
        return new(member =>
        {
            string path = MemberPath(root, member);
            return new(member, "disk", path, File.ReadAllBytes(path));
        }, () => Directory.EnumerateFiles(root, "*", new EnumerationOptions
        {
            RecurseSubdirectories = true,
            AttributesToSkip = FileAttributes.ReparsePoint
        }).Select(path => Path.GetRelativePath(root, path).Replace('\\', '/')));
    }

    public static ResourceCatalog Read(WorldResources resources, string ns) =>
        new(member => ReadMounted(resources, ns, member), () => resources.Names(ns));

    internal static ResourceBlob ReadMounted(WorldResources resources, string ns, string member)
    {
        var mounted = resources.Read(ns, member);
        return new(member, mounted.Source, mounted.Origin, mounted.Data, mounted.RootBlock);
    }

    public TableManager OpenTableManager(IEnumerable<int>? tableIds = null)
    {
        var ids = tableIds ?? Rows.Where(r => r.Id.HasValue && r.Status == "ok").Select(r => r.Id!.Value).Distinct();
        return TableManager.Load(ReadBlob, ids);
    }

    internal Registration SingleRegistration(int id)
    {
        var rows = Rows.Where(r => r.Id == id).ToArray();
        if (rows.Length == 0) throw new FileNotFoundException("table not registered");
        if (rows.Length != 1 || rows[0].Status != "ok") throw new InvalidDataException("unsupported table registration");
        return rows[0];
    }

    public IReadOnlyList<ScheduleRow> ReadScheduleRows(int id, int expectedKeyColumn, int expectedFirstRecord)
    {
        var registration = SingleRegistration(id);
        if (registration.KeyColumn != expectedKeyColumn || registration.FirstRecord != expectedFirstRecord)
            throw new InvalidDataException("unsupported schedule table registration");
        return ReadScheduleRows(registration);
    }

    internal IReadOnlyList<ScheduleRow> ReadScheduleRows(Registration registration, Action<string,int>? invalidKey = null, Func<string,byte[]>? read = null)
    {
        List<ScheduleRow> rows = [];
        foreach (var member in registration.Members)
        {
            var data = read == null ? ReadMember(member) : read(member);
            KeyIndex.Scan(data, registration.KeyColumn, registration.FirstRecord, null, null,
                readRow: (record, key, cells) =>
                {
                    if (key is not int id)
                    {
                        if (cells.All(string.IsNullOrEmpty)) return;
                        if (invalidKey == null) throw new InvalidDataException($"invalid schedule key {member}:{record}");
                        invalidKey(member, record);
                        return;
                    }
                    rows.Add(new(id, member, record, cells));
                });
        }
        return rows;
    }

    public FieldResult Lookup(int id, int key, int column)
    {
        ArgumentOutOfRangeException.ThrowIfNegative(column);
        Registration table;
        try { table = SingleRegistration(id); }
        catch (FileNotFoundException ex) { return new("not_registered", [], FileName, ex.Message); }
        catch (InvalidDataException ex) { return new("unsupported_format", [], FileName, ex.Message); }

        var matches = new List<FieldSource>();
        string? decoded=null;
        foreach (string member in table.Members)
        {
            try
            {
                KeyIndex.Scan(ReadMember(member), table.KeyColumn, table.FirstRecord, column, null, key,
                    (row, value, raw, codec) =>
                    {
                        matches.Add(new(member,row,column,raw == null ? null : Convert.ToHexString(raw),
                            value == null ? null : Convert.ToHexString(value)));
                        try { decoded=value == null ? null : codec.GetString(value); }
                        catch (DecoderFallbackException) { decoded=null; } // Keep raw evidence for malformed fields.
                    });
            }
            catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException or UnauthorizedAccessException or NotSupportedException)
            {
                // A match in an earlier member is not evidence of uniqueness if this scan failed.
                return new(Failure(ex), matches, member, ex.Message);
            }
        }
        string status = matches.Count switch
        {
            0 => "missing_key",
            > 1 => "duplicate_key",
            _ => matches[0].ValueHex switch { null => "missing_column", "" => "empty", _ => "ok" }
        };
        return new(status, matches) { Text = matches.Count==1 ? decoded : null };
    }

    internal static string Failure(Exception ex) => ex switch
    {
        FileNotFoundException or DirectoryNotFoundException => "missing_file",
        IOException or UnauthorizedAccessException => "io_error",
        _ => "unsupported_format"
    };

    internal string MemberStatus(string member)
    {
        try { ReadBlob(member); return "ok"; }
        catch (Exception ex) when (ex is IOException or InvalidDataException or ArgumentException or UnauthorizedAccessException or NotSupportedException)
        { return Failure(ex); }
    }

    internal static string MemberPath(string root, string member)
    {
        // Check each directory as well as the file so a link cannot redirect a member outside the root.
        string path = root;
        foreach (string part in member.Split([Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar], StringSplitOptions.RemoveEmptyEntries))
        {
            path = Path.GetFullPath(Path.Combine(path, part));
            FileSystemInfo info = Directory.Exists(path) ? new DirectoryInfo(path) : new FileInfo(path);
            path = info.ResolveLinkTarget(true)?.FullName ?? path;
            string relative = Path.GetRelativePath(root, path);
            if (Path.IsPathRooted(relative) || relative == ".." || relative.StartsWith(".." + Path.DirectorySeparatorChar, StringComparison.Ordinal))
                throw new InvalidDataException("unsupported table registration");
        }
        return path;
    }

}
