using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Skills;

public sealed record PassiveAssignment(int GroupId, int RecordKey, LoadedTableRow Group, LoadedTableRow Skill);

public sealed record PassiveGroupCounts(
    int GroupRows,
    int EmptyEndpoints,
    int ReversedRanges,
    int InvalidEndpoints,
    int References,
    int MissingReferences,
    int ZeroSkillIds,
    int InvalidSkillIds,
    int Writes,
    int Overwrites);

public sealed class PassiveGroupIndex
{
    public const int GroupTable = 1041;
    public const int SkillTable = 1039;
    public const int RangeColumn = 7;
    public const int SkillIdColumn = 17;

    public IReadOnlyDictionary<int, PassiveAssignment> Assignments { get; }
    public PassiveGroupCounts Counts { get; }
    public string Status { get; }
    public string[] MissingMembers { get; }
    public IReadOnlyList<ResourceProvenance> Sources { get; }

    private PassiveGroupIndex(
        Dictionary<int, PassiveAssignment> assignments,
        PassiveGroupCounts counts,
        string status,
        string[] missingMembers,
        ResourceProvenance[] sources)
    {
        Assignments = assignments;
        Counts = counts;
        Status = status;
        MissingMembers = missingMembers;
        Sources = sources;
    }

    public static PassiveGroupIndex FromTables(
        IReadOnlyDictionary<int, LoadedTable> tables,
        IReadOnlyDictionary<int, IReadOnlyList<string>>? missingMembers = null)
    {
        tables.TryGetValue(GroupTable, out var groups);
        tables.TryGetValue(SkillTable, out var skills);

        var missing = new List<string>();
        if (missingMembers != null)
        {
            if (missingMembers.TryGetValue(GroupTable, out var gm)) missing.AddRange(gm);
            if (missingMembers.TryGetValue(SkillTable, out var sm)) missing.AddRange(sm);
        }

        var sources = new List<ResourceProvenance>();
        if (groups != null) sources.AddRange(groups.Members);
        if (skills != null) sources.AddRange(skills.Members);

        int groupRows = 0, emptyEndpoints = 0, reversedRanges = 0, invalidEndpoints = 0;
        int references = 0, missingRefs = 0, zeroSkillIds = 0, invalidSkillIds = 0;
        int writes = 0, overwrites = 0;
        var assignments = new Dictionary<int, PassiveAssignment>();
        string status;

        if (groups == null || skills == null)
        {
            status = "tables_unavailable";
        }
        else if (groups.Registration.KeyColumn != 1 ||
                 skills.Registration.KeyColumn != 1 ||
                 groups.TypeCode(RangeColumn) != 4 ||
                 skills.TypeCode(SkillIdColumn) != 0)
        {
            status = "incompatible_schema";
        }
        else
        {
            var skillRows = new Dictionary<int, LoadedTableRow>(skills.ByKey);
            foreach (var row in skills.Records)
            {
                try
                {
                    string rawKey = Cell(row, 1).Trim();
                    int key = rawKey.Length > 0 ? TableReader.ParseInt(rawKey) : 0;
                    if (key == 0)
                    {
                        skillRows[0] = row;
                    }
                }
                catch (Exception ex) when (ex is FormatException or OverflowException)
                {
                }
            }

            var skillKeys = skillRows.Keys.OrderBy(k => k).ToArray();
            foreach (var row in groups.Records)
            {
                groupRows++;
                var parts = Cell(row, RangeColumn).Split('*', 2);
                string firstRaw = parts.Length > 0 ? parts[0] : "";
                string lastRaw = parts.Length > 1 ? parts[1] : "";
                if (string.IsNullOrWhiteSpace(firstRaw) && string.IsNullOrWhiteSpace(lastRaw))
                {
                    emptyEndpoints++;
                }

                int groupId, first, last;
                try
                {
                    string gidRaw = Cell(row, 1).Trim();
                    groupId = gidRaw.Length > 0 ? TableReader.ParseInt(gidRaw) : 0;
                    first = string.IsNullOrWhiteSpace(firstRaw) ? 0 : TableReader.ParseInt(firstRaw);
                    last = string.IsNullOrWhiteSpace(lastRaw) ? 0 : TableReader.ParseInt(lastRaw);
                }
                catch (Exception ex) when (ex is FormatException or OverflowException)
                {
                    invalidEndpoints++;
                    continue;
                }

                if (first > last)
                {
                    reversedRanges++;
                    continue;
                }

                int lo = LowerBound(skillKeys, first);
                int hi = UpperBound(skillKeys, last);
                references += last - first + 1;
                missingRefs += last - first + 1 - (hi - lo);

                for (int idx = lo; idx < hi; idx++)
                {
                    int recordKey = skillKeys[idx];
                    var skill = skillRows[recordKey];
                    int skillId;
                    try
                    {
                        string sidRaw = Cell(skill, SkillIdColumn).Trim();
                        skillId = sidRaw.Length > 0 ? TableReader.ParseInt(sidRaw) : 0;
                    }
                    catch (Exception ex) when (ex is FormatException or OverflowException)
                    {
                        invalidSkillIds++;
                        continue;
                    }

                    if (skillId == 0)
                    {
                        zeroSkillIds++;
                        continue;
                    }

                    writes++;
                    if (assignments.ContainsKey(skillId)) overwrites++;
                    assignments[skillId] = new PassiveAssignment(groupId, recordKey, row, skill);
                }
            }

            status = missing.Count > 0 || groups.Members.Count == 0 || skills.Members.Count == 0 ||
                     invalidEndpoints > 0 || invalidSkillIds > 0
                ? "partial"
                : "loaded";
        }

        return new PassiveGroupIndex(
            assignments,
            new PassiveGroupCounts(
                groupRows, emptyEndpoints, reversedRanges, invalidEndpoints,
                references, missingRefs, zeroSkillIds, invalidSkillIds, writes, overwrites),
            status,
            missing.ToArray(),
            sources.ToArray());
    }

    public PassiveAssignment? Query(int skillId) => Assignments.GetValueOrDefault(skillId);

    private static string Cell(LoadedTableRow row, int column) =>
        column < row.Cells.Length ? row.Cells[column] : "";

    private static int LowerBound(int[] sorted, int target)
    {
        int lo = 0, hi = sorted.Length;
        while (lo < hi)
        {
            int mid = lo + (hi - lo) / 2;
            if (sorted[mid] < target) lo = mid + 1;
            else hi = mid;
        }
        return lo;
    }

    private static int UpperBound(int[] sorted, int target)
    {
        int lo = 0, hi = sorted.Length;
        while (lo < hi)
        {
            int mid = lo + (hi - lo) / 2;
            if (sorted[mid] <= target) lo = mid + 1;
            else hi = mid;
        }
        return lo;
    }
}
