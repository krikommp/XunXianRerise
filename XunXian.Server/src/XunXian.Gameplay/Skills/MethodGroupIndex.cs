using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Skills;

public sealed record MethodSourceLocation(int TableId, string Path, int Line);

public sealed record MethodRecord(int TableId, LoadedTableRow Row)
{
    public MethodSourceLocation Source => new(TableId, Row.Path, Row.Line);
}

public sealed record MethodGroup(MethodRecord Record, int[] MethodIds);

public sealed record TriggerEntry(
    int TriggerId,
    MethodRecord? Record,
    string Status,
    int? EventType = null,
    bool? StartupAdmitted = null,
    int? RawType = null);

public sealed record ChildUnitReference(int? UnitId, MethodRecord? Target, string Status)
{
    public int? RuntimeKey => Status == "runtime_value" && UnitId.HasValue ? -10000 - UnitId.Value : null;
}

public sealed record MethodIndexDiagnostics(
    int[] LoadedTables,
    int[] UnavailableTables,
    int[] IncompatibleTables,
    int DuplicateRows,
    int InvalidRows);

public sealed record TriggerIndexDiagnostics(
    int[] LoadedTables,
    int[] UnavailableTables,
    int InvalidMethodRows);

public sealed class MethodUnitIndex
{
    public static readonly int[] UnitTables = [199, 226, 228, 230, 1402, 1412];
    public static readonly int[] UnitTriggerTables = UnitTables.Select(t => t + 1).ToArray();
    public static readonly int[] MethodUnitInputs = [.. UnitTables, .. UnitTriggerTables];

    public IReadOnlyDictionary<int, MethodRecord> Units { get; }
    public IReadOnlyDictionary<int, TriggerEntry[]> Triggers { get; }
    public IReadOnlyDictionary<(int OwnerId, int Ordinal), ChildUnitReference> Children { get; }
    public MethodIndexDiagnostics UnitSources { get; }
    public TriggerIndexDiagnostics TriggerSources { get; }
    public IReadOnlyDictionary<int, IReadOnlyList<string>> MissingMembers { get; }

    public bool Complete =>
        UnitSources.UnavailableTables.Length == 0 &&
        UnitSources.IncompatibleTables.Length == 0 &&
        UnitSources.InvalidRows == 0 &&
        !UnitTables.Any(MissingMembers.ContainsKey);

    private MethodUnitIndex(
        Dictionary<int, MethodRecord> units,
        Dictionary<int, TriggerEntry[]> triggers,
        Dictionary<(int OwnerId, int Ordinal), ChildUnitReference> children,
        MethodIndexDiagnostics unitSources,
        TriggerIndexDiagnostics triggerSources,
        Dictionary<int, IReadOnlyList<string>> missingMembers)
    {
        Units = units;
        Triggers = triggers;
        Children = children;
        UnitSources = unitSources;
        TriggerSources = triggerSources;
        MissingMembers = missingMembers;
    }

    public static (string[] Cells, int EventTableId) ResolveUnit(TableManager manager, int unitId)
    {
        ArgumentNullException.ThrowIfNull(manager);
        foreach (int bank in UnitTables)
        {
            if (manager.Tables.TryGetValue(bank, out var table) && table.ByKey.ContainsKey(unitId))
            {
                return (table.Row(unitId).Cells, bank + 1);
            }
        }
        throw new KeyNotFoundException($"unknown method unit: {unitId}");
    }

    public static MethodUnitIndex FromTables(
        IReadOnlyDictionary<int, LoadedTable> tables,
        IReadOnlyDictionary<int, IReadOnlyList<string>> missingMembers)
    {
        var (units, unitDiag) = MethodGroupIndex.IndexRecords(tables, UnitTables);
        var (triggers, triggerDiag) = MethodGroupIndex.IndexTriggers(tables, units, UnitTriggerTables);
        var missing = new Dictionary<int, IReadOnlyList<string>>();
        foreach (int key in MethodUnitInputs)
        {
            if (missingMembers.TryGetValue(key, out var list))
            {
                missing[key] = list;
            }
        }

        bool complete = unitDiag.UnavailableTables.Length == 0 &&
                        unitDiag.IncompatibleTables.Length == 0 &&
                        unitDiag.InvalidRows == 0 &&
                        !UnitTables.Any(missing.ContainsKey);
        var children = MethodGroupIndex.BuildChildren(triggers, units, complete);
        return new MethodUnitIndex(units, triggers, children, unitDiag, triggerDiag, missing);
    }
}

public sealed class MethodGroupIndex
{
    public static readonly int[] GroupTables = [181, 184, 187, 190, 193, 196, 214, 217, 220, 1362, 1365];
    public static readonly int[] MethodTables = GroupTables.Select(g => g + 1).ToArray();
    public static readonly int[] TriggerTables = MethodTables.Select(m => m + 1).ToArray();
    public static readonly int[] MethodGroupInputs = [.. MethodTables, .. TriggerTables, .. GroupTables];

    public IReadOnlyDictionary<int, MethodRecord> Methods { get; }
    public IReadOnlyDictionary<int, MethodGroup> Groups { get; }
    public MethodIndexDiagnostics MethodSources { get; }
    public MethodIndexDiagnostics GroupSources { get; }
    public IReadOnlyDictionary<int, IReadOnlyList<string>> MissingMembers { get; }
    public IReadOnlyDictionary<int, TriggerEntry[]> Triggers { get; }
    public TriggerIndexDiagnostics TriggerSources { get; }
    public IReadOnlyDictionary<(int OwnerId, int Ordinal), ChildUnitReference> Children { get; }

    private MethodGroupIndex(
        Dictionary<int, MethodRecord> methods,
        Dictionary<int, MethodGroup> groups,
        MethodIndexDiagnostics methodSources,
        MethodIndexDiagnostics groupSources,
        Dictionary<int, IReadOnlyList<string>> missingMembers,
        Dictionary<int, TriggerEntry[]> triggers,
        TriggerIndexDiagnostics triggerSources,
        Dictionary<(int OwnerId, int Ordinal), ChildUnitReference> children)
    {
        Methods = methods;
        Groups = groups;
        MethodSources = methodSources;
        GroupSources = groupSources;
        MissingMembers = missingMembers;
        Triggers = triggers;
        TriggerSources = triggerSources;
        Children = children;
    }

    public static MethodGroupIndex FromTables(
        IReadOnlyDictionary<int, LoadedTable> tables,
        IReadOnlyDictionary<int, IReadOnlyList<string>> missingMembers,
        MethodUnitIndex? unitIndex = null)
    {
        var (methods, methodDiag) = IndexRecords(tables, MethodTables);
        var (groups, groupDiag) = IndexGroups(tables, GroupTables);
        var (triggers, triggerDiag) = IndexTriggers(tables, methods, TriggerTables);
        var missing = new Dictionary<int, IReadOnlyList<string>>();
        foreach (int tableId in MethodGroupInputs)
        {
            if (missingMembers.TryGetValue(tableId, out var list))
            {
                missing[tableId] = list;
            }
        }
        var children = BuildChildren(
            triggers,
            unitIndex?.Units ?? new Dictionary<int, MethodRecord>(),
            unitIndex != null && unitIndex.Complete);
        return new MethodGroupIndex(methods, groups, methodDiag, groupDiag, missing, triggers, triggerDiag, children);
    }

    public MethodRecord? Resolve(int groupId, int ordinal)
    {
        if (!Groups.TryGetValue(groupId, out var group) || (uint)ordinal >= (uint)group.MethodIds.Length)
        {
            return null;
        }
        return Methods.GetValueOrDefault(group.MethodIds[ordinal]);
    }

    public IReadOnlyDictionary<int, TriggerEntry[]> StartupEvents(int methodId)
    {
        var byEvent = new Dictionary<int, List<TriggerEntry>>();
        if (Triggers.TryGetValue(methodId, out var entries))
        {
            foreach (var entry in entries)
            {
                if (entry.StartupAdmitted == true && entry.EventType.HasValue)
                {
                    if (!byEvent.TryGetValue(entry.EventType.Value, out var list))
                    {
                        list = [];
                        byEvent[entry.EventType.Value] = list;
                    }
                    list.Add(entry);
                }
            }
        }
        return byEvent.ToDictionary(kv => kv.Key, kv => kv.Value.ToArray());
    }

    internal static (Dictionary<int, MethodRecord> Records, MethodIndexDiagnostics Diagnostics) IndexRecords(
        IReadOnlyDictionary<int, LoadedTable> tables,
        int[] sequence)
    {
        var records = new Dictionary<int, MethodRecord>();
        var loaded = new List<int>();
        var unavailable = new List<int>();
        var incompatible = new List<int>();
        int duplicateRows = 0;
        int invalidRows = 0;

        foreach (int tableId in sequence)
        {
            if (!tables.TryGetValue(tableId, out var table))
            {
                unavailable.Add(tableId);
                continue;
            }
            if (table.Registration.KeyColumn != 1)
            {
                incompatible.Add(tableId);
                continue;
            }
            loaded.Add(tableId);
            foreach (var row in table.Records)
            {
                int key;
                try
                {
                    if (row.Cells.Length <= 1) throw new IndexOutOfRangeException();
                    key = TableReader.ParseInt(row.Cells[1]);
                }
                catch (Exception ex) when (ex is IndexOutOfRangeException or FormatException or OverflowException)
                {
                    invalidRows++;
                    continue;
                }
                if (records.ContainsKey(key))
                {
                    duplicateRows++;
                    continue;
                }
                records[key] = new MethodRecord(tableId, row);
            }
        }

        return (records, new MethodIndexDiagnostics(
            loaded.ToArray(), unavailable.ToArray(), incompatible.ToArray(), duplicateRows, invalidRows));
    }

    internal static (Dictionary<int, MethodGroup> Groups, MethodIndexDiagnostics Diagnostics) IndexGroups(
        IReadOnlyDictionary<int, LoadedTable> tables,
        int[] sequence)
    {
        var records = new Dictionary<int, MethodGroup>();
        var loaded = new List<int>();
        var unavailable = new List<int>();
        var incompatible = new List<int>();
        int duplicateRows = 0;
        int invalidRows = 0;

        foreach (int tableId in sequence)
        {
            if (!tables.TryGetValue(tableId, out var table))
            {
                unavailable.Add(tableId);
                continue;
            }
            if (table.Registration.KeyColumn != 1 || table.TypeCode(2) != 4)
            {
                incompatible.Add(tableId);
                continue;
            }
            loaded.Add(tableId);
            foreach (var row in table.Records)
            {
                int key;
                int[] ids;
                try
                {
                    if (row.Cells.Length <= 1) throw new IndexOutOfRangeException();
                    key = TableReader.ParseInt(row.Cells[1]);
                    string raw = row.Cells.Length > 2 ? row.Cells[2] : "";
                    ids = raw.Length == 0 ? [] : raw.Split('*').Select(TableReader.ParseInt).ToArray();
                }
                catch (Exception ex) when (ex is IndexOutOfRangeException or FormatException or OverflowException)
                {
                    invalidRows++;
                    continue;
                }
                if (records.ContainsKey(key))
                {
                    duplicateRows++;
                    continue;
                }
                records[key] = new MethodGroup(new MethodRecord(tableId, row), ids);
            }
        }

        return (records, new MethodIndexDiagnostics(
            loaded.ToArray(), unavailable.ToArray(), incompatible.ToArray(), duplicateRows, invalidRows));
    }

    internal static (Dictionary<int, TriggerEntry[]> References, TriggerIndexDiagnostics Diagnostics) IndexTriggers(
        IReadOnlyDictionary<int, LoadedTable> tables,
        IReadOnlyDictionary<int, MethodRecord> methods,
        int[] sequence)
    {
        var available = new Dictionary<int, LoadedTable>();
        var unavailable = new List<int>();
        var direct = new HashSet<int>();

        foreach (int key in sequence)
        {
            if (tables.TryGetValue(key, out var table) && table.Registration.KeyColumn == 0)
            {
                available[key] = table;
                if (table.ByKey.Count > 0 && table.ByKey.Keys.Min() >= 0 && table.ByKey.Keys.Max() <= 65529)
                {
                    direct.Add(key);
                }
            }
            else
            {
                unavailable.Add(key);
            }
        }

        var references = new Dictionary<int, TriggerEntry[]>();
        int invalidRows = 0;

        foreach (var (key, method) in methods)
        {
            string raw = method.Row.Cells.Length > 2 ? method.Row.Cells[2] : "";
            if (raw.Length == 0) continue;

            int[] ids;
            try
            {
                ids = raw.Split('*').Select(TableReader.ParseInt).ToArray();
            }
            catch (Exception ex) when (ex is FormatException or OverflowException)
            {
                invalidRows++;
                continue;
            }

            int tableId = method.TableId + 1;
            available.TryGetValue(tableId, out var table);
            var edges = new TriggerEntry[ids.Length];
            for (int i = 0; i < ids.Length; i++)
            {
                int triggerId = ids[i];
                if (table == null)
                {
                    edges[i] = new TriggerEntry(triggerId, null, "table_unavailable");
                }
                else if (table.AmbiguousKeys.Contains(triggerId) && !direct.Contains(tableId))
                {
                    edges[i] = new TriggerEntry(triggerId, null, "ambiguous_trigger");
                }
                else if (table.ByKey.TryGetValue(triggerId, out var row))
                {
                    edges[i] = CreateTriggerEntry(triggerId, tableId, row);
                }
                else
                {
                    edges[i] = new TriggerEntry(triggerId, null, "missing_trigger");
                }
            }
            references[key] = edges;
        }

        return (references, new TriggerIndexDiagnostics(available.Keys.ToArray(), unavailable.ToArray(), invalidRows));
    }

    internal static Dictionary<(int OwnerId, int Ordinal), ChildUnitReference> BuildChildren(
        IReadOnlyDictionary<int, TriggerEntry[]> triggers,
        IReadOnlyDictionary<int, MethodRecord> units,
        bool complete)
    {
        var result = new Dictionary<(int, int), ChildUnitReference>();
        foreach (var (ownerId, entries) in triggers)
        {
            for (int ordinal = 0; ordinal < entries.Length; ordinal++)
            {
                var entry = entries[ordinal];
                if (entry.StartupAdmitted == true && entry.RawType == 10002 && entry.Record != null)
                {
                    result[(ownerId, ordinal)] = ResolveChild(entry.Record.Row.Cells, units, complete);
                }
            }
        }
        return result;
    }

    private static ChildUnitReference ResolveChild(
        string[] fields,
        IReadOnlyDictionary<int, MethodRecord> units,
        bool complete)
    {
        int unitId;
        try
        {
            string raw = fields.Length > 4 && fields[4].Length > 0 ? fields[4] : "0";
            unitId = TableReader.ParseInt(raw);
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            return new ChildUnitReference(null, null, "invalid_unit_id");
        }

        if (unitId < -10000)
        {
            return new ChildUnitReference(unitId, null, "runtime_value");
        }

        var target = units.GetValueOrDefault(unitId);
        string status = target != null
            ? "found"
            : (complete ? "missing_unit" : "unit_tables_incomplete");
        return new ChildUnitReference(unitId, target, status);
    }

    private static TriggerEntry CreateTriggerEntry(int triggerId, int tableId, LoadedTableRow row)
    {
        var record = new MethodRecord(tableId, row);
        int ev;
        int rawType;
        try
        {
            string evRaw = row.Cells.Length > 1 && row.Cells[1].Length > 0 ? row.Cells[1] : "0";
            string typeRaw = row.Cells.Length > 2 && row.Cells[2].Length > 0 ? row.Cells[2] : "0";
            ev = TableReader.ParseInt(evRaw) & 255;
            rawType = TableReader.ParseInt(typeRaw);
        }
        catch (Exception ex) when (ex is FormatException or OverflowException)
        {
            return new TriggerEntry(triggerId, record, "invalid_trigger_fields");
        }

        int category = rawType is >= 10000 and <= 39999 ? rawType / 10000 - 1 : rawType;
        bool admitted = category is 0 or 1 && ev <= 7;
        return new TriggerEntry(triggerId, record, "found", ev, admitted, rawType);
    }
}
