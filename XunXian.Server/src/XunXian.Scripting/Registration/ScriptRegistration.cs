using System.Text.RegularExpressions;
using XunXian.Resources.Tables;
using XunXian.Resources.Text;

namespace XunXian.Scripting.Registration;

public sealed record CallbackSignature(string ReturnType, string Name, string[] Parameters)
{
    public bool Matches(CallbackSignature? other) =>
        other != null &&
        ReturnType == other.ReturnType &&
        Name == other.Name &&
        Parameters.SequenceEqual(other.Parameters);
}

public sealed record CallbackSlot(
    int SlotIndex,
    int Column,
    string? Declaration,
    string? FunctionName,
    CallbackSignature? Signature,
    string? PlayerArgumentRaw,
    int? PlayerArgumentPosition,
    string[] Issues);

public sealed record ScriptRegistrationRow(
    string Path,
    int Line,
    int? RowKey,
    string? ScriptKey,
    string? PermissionRaw,
    string[] RawFields,
    string[] Issues,
    int[] InvalidSlots);

public sealed record BindingQueryRow(
    string Path,
    int Line,
    int? RowKey,
    string ScriptKey,
    string[] SourcePaths,
    string? FlagRaw,
    int? FlagValue,
    string State);

public sealed partial class ScriptRegistration
{
    public const int TableId = 149;
    public const int FirstSlotColumn = 3;

    [GeneratedRegex(@"^\s*(void|int)\s+([A-Za-z_]\w*)\s*\(([^()]*)\)\s*;?\s*$", RegexOptions.CultureInvariant)]
    private static partial Regex SignatureRegex();

    [GeneratedRegex(@"^(?:int(?:\s+[A-Za-z_]\w*)?|void\s*\*(?:\s*[A-Za-z_]\w*)?)$", RegexOptions.CultureInvariant)]
    private static partial Regex ParameterRegex();

    [GeneratedRegex(@"^[0-9]+$", RegexOptions.CultureInvariant)]
    private static partial Regex UnsignedIntRegex();

    [GeneratedRegex(@"^\s*([+-]?[0-9]+)", RegexOptions.CultureInvariant)]
    private static partial Regex LeadingIntRegex();

    public IReadOnlyList<ResourceProvenance> Sources { get; }
    public (int HeaderLine, int ArgumentLine) MetadataLines { get; }
    public CallbackSlot[] Slots { get; }
    public ScriptRegistrationRow[] Rows { get; }
    public IReadOnlyDictionary<string, ScriptRegistrationRow[]> ByScript { get; }
    public IReadOnlyDictionary<string, string[]> PathsByStem { get; }

    public ScriptRegistration(LoadedTable table, IReadOnlyDictionary<string, ScriptSource> scripts)
    {
        ArgumentNullException.ThrowIfNull(table);
        ArgumentNullException.ThrowIfNull(scripts);

        if (table.Members.Count == 0)
        {
            throw new InvalidDataException("table 149 has no loaded member");
        }
        if (table.Records.Count < 3)
        {
            throw new InvalidDataException("table 149 requires a declaration row, an argument row and registrations");
        }

        var header = table.Records[0];
        var arguments = table.Records[1];
        if (table.Registration.FirstRecord != 0 || Field(header.Cells, 0) != "**id")
        {
            throw new InvalidDataException("table 149 lacks the declaration row at physical record 0");
        }
        if (Field(arguments.Cells, 2) != "iPlayerID位置")
        {
            throw new InvalidDataException("table 149 lacks the player-argument row at physical record 1");
        }

        Sources = table.Members;
        MetadataLines = (header.Line, arguments.Line);

        int slotCount = Math.Max(0, header.Cells.Length - FirstSlotColumn);
        Slots = new CallbackSlot[slotCount];
        for (int i = 0; i < slotCount; i++)
        {
            Slots[i] = ParseSlot(header.Cells, arguments.Cells, FirstSlotColumn + i);
        }

        var rows = new List<ScriptRegistrationRow>(table.Records.Count - 2);
        var byScript = new Dictionary<string, List<ScriptRegistrationRow>>(StringComparer.Ordinal);
        for (int i = 2; i < table.Records.Count; i++)
        {
            var row = ParseRow(table.Records[i], Slots, header.Cells.Length);
            rows.Add(row);
            if (row.ScriptKey != null)
            {
                if (!byScript.TryGetValue(row.ScriptKey, out var list))
                {
                    list = [];
                    byScript[row.ScriptKey] = list;
                }
                list.Add(row);
            }
        }

        Rows = rows.ToArray();
        ByScript = byScript.ToDictionary(kv => kv.Key, kv => kv.Value.ToArray(), StringComparer.Ordinal);

        var paths = new Dictionary<string, List<string>>(StringComparer.Ordinal);
        foreach (var path in scripts.Keys.OrderBy(k => k, StringComparer.Ordinal))
        {
            if (path.EndsWith(".c", StringComparison.Ordinal))
            {
                string stem = Path.GetFileNameWithoutExtension(path);
                if (!paths.TryGetValue(stem, out var list))
                {
                    list = [];
                    paths[stem] = list;
                }
                list.Add(path);
            }
        }
        PathsByStem = paths.ToDictionary(kv => kv.Key, kv => kv.Value.ToArray(), StringComparer.Ordinal);
    }

    public CallbackSlot Slot(int index)
    {
        if ((uint)index >= (uint)Slots.Length)
        {
            throw new ArgumentOutOfRangeException(nameof(index), $"unknown table 149 callback slot {index}");
        }
        return Slots[index];
    }

    public BindingQueryRow? QueryBinding(string scriptKey, int slotIndex)
    {
        if (!IsAsciiNoNul(scriptKey))
        {
            throw new ArgumentException("connection keys must be ASCII text without NUL", nameof(scriptKey));
        }

        var slot = Slot(slotIndex);
        string folded = scriptKey.ToLowerInvariant();
        var matchingRow = Rows.FirstOrDefault(r =>
            r.ScriptKey != null &&
            IsAsciiNoNul(r.ScriptKey) &&
            r.ScriptKey.Equals(folded, StringComparison.OrdinalIgnoreCase));
        if (matchingRow == null)
        {
            return null;
        }

        bool slotPresent = slot.Column < matchingRow.RawFields.Length;
        string? raw = slotPresent ? matchingRow.RawFields[slot.Column] : null;
        int? flag = slotPresent ? ParseIntegerCell(raw) : null;

        string state;
        if (!slotPresent) state = "slot_absent";
        else if (flag == null) state = "flag_conversion_unverified";
        else if (flag != 1) state = "disabled";
        else if (string.IsNullOrEmpty(slot.Declaration)) state = "declaration_missing";
        else state = "awaiting_module_and_declaration_result";

        string[] sourcePaths = PathsByStem.GetValueOrDefault(matchingRow.ScriptKey!) ?? [];
        return new BindingQueryRow(
            matchingRow.Path,
            matchingRow.Line,
            matchingRow.RowKey,
            matchingRow.ScriptKey!,
            sourcePaths,
            raw,
            flag,
            state);
    }

    public static CallbackSignature? ParseSignature(string? text)
    {
        var m = SignatureRegex().Match(text ?? "");
        if (!m.Success) return null;

        string ret = m.Groups[1].Value;
        string name = m.Groups[2].Value;
        string argsRaw = m.Groups[3].Value;
        var parameters = new List<string>();

        if (!string.IsNullOrWhiteSpace(argsRaw))
        {
            foreach (var part in argsRaw.Split(','))
            {
                string trimmed = part.Trim();
                if (!ParameterRegex().IsMatch(trimmed))
                {
                    return null;
                }
                parameters.Add(trimmed.StartsWith("void", StringComparison.Ordinal) ? "void*" : "int");
            }
        }

        return new CallbackSignature(ret, name, parameters.ToArray());
    }

    public static int? ParseIntegerCell(string? raw)
    {
        var m = LeadingIntRegex().Match(raw ?? "");
        if (!m.Success) return 0;
        return int.TryParse(m.Groups[1].Value, out int value) ? value : null;
    }

    private static CallbackSlot ParseSlot(string[] header, string[] playerArgs, int column)
    {
        string? declaration = Field(header, column);
        var signature = ParseSignature(declaration);
        string? playerRaw = Field(playerArgs, column);
        int? playerPos = ParseUnsigned(playerRaw);
        var issues = new List<string>();
        if (signature == null)
        {
            issues.Add(!string.IsNullOrEmpty(declaration) ? "unsupported_declaration" : "missing_declaration");
        }
        if (playerPos == null || (signature != null && playerPos.Value > signature.Parameters.Length))
        {
            issues.Add("invalid_player_argument");
        }
        return new CallbackSlot(
            column - FirstSlotColumn,
            column,
            declaration,
            signature?.Name,
            signature,
            playerRaw,
            playerPos,
            issues.ToArray());
    }

    private static ScriptRegistrationRow ParseRow(LoadedTableRow row, CallbackSlot[] slots, int width)
    {
        var cells = row.Cells;
        int? key = ParseUnsigned(Field(cells, 0));
        string? script = Field(cells, 2);
        var issues = new List<string>();
        if (key == null) issues.Add("invalid_row_key");
        if (string.IsNullOrEmpty(script) || script.Trim() != script || script.IndexOfAny(['/', '\\', '\0']) >= 0)
        {
            issues.Add("invalid_script_key");
        }
        string? perm = Field(cells, 1);
        if (ParseUnsigned(perm) == null) issues.Add("invalid_permission");
        if (cells.Length != width) issues.Add("wrong_column_count");

        var invalidSlots = slots
            .Where(s => Field(cells, s.Column) is not ("0" or "1"))
            .Select(s => s.SlotIndex)
            .ToArray();

        return new ScriptRegistrationRow(
            row.Path, row.Line, key, script, perm, cells, issues.ToArray(), invalidSlots);
    }

    private static string? Field(string[] cells, int column) => column < cells.Length ? cells[column] : null;

    private static int? ParseUnsigned(string? raw) =>
        raw != null && UnsignedIntRegex().IsMatch(raw) && int.TryParse(raw, out int v) ? v : null;

    private static bool IsAsciiNoNul(string s)
    {
        foreach (char c in s)
        {
            if (c > 0x7f || c == '\0') return false;
        }
        return true;
    }
}
