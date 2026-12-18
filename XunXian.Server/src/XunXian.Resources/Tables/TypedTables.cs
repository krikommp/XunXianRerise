namespace XunXian.Resources.Tables;

public static class KnownTableIds
{
    public const int PlayerAttribute = 22;
    public const int Level = 32;
    public const int GlobalSetting = 23;
    public const int Box = 39;
    public const int Item = 41;
    public const int ItemUse = 43;
    public const int Animation = 63;
    public const int NpcTemplate = 82;
    public const int RideLink = 84;
    public const int Ride = 85;
    public const int NpcFight = 88;
    public const int Drop = 118;
    public const int Model = 141;
    public const int ScriptRegistry = 149;
    public const int Career = 153;
    public const int StateTrait = 203;
    public const int StateData = 204;
    public const int StateGroup = 205;
    public const int StateBinding = 208;
    public const int GiftPackage = 966;

    public static readonly int[] MethodUnitBanks = [199, 226, 228, 230, 1402, 1412];
}

public readonly record struct PlayerAttributeTableRow(LoadedTableRow Row)
{
    public bool SyncOnEntry => Row.Cells.Length > 2 && int.TryParse(Row.Cells[2], out int value) && value != 0;
}

public readonly record struct ItemTableRow(LoadedTableRow Row)
{
    public string Name => Row.Cells[1];
    public int Category => TableReader.ParseInt(Row.Cells[2]);
    public int MaxStack => TableReader.ParseInt(Row.Cells[7]);
    public int MinLevel => TableReader.ParseInt(OrZero(Row.Cells[11]));
    public int Durability => TableReader.ParseInt(OrZero(Row.Cells[18]));
    public int UseId => TableReader.ParseInt(OrZero(Row.Cells[30]));
    public bool HasExpiry => !string.IsNullOrWhiteSpace(Row.Cells[39]) || !string.IsNullOrWhiteSpace(Row.Cells[40]);
    public string Timer => Row.Cells[40].Trim();
    public int BindingKind => TableReader.ParseInt(OrZero(Row.Cells[42]));

    public static ItemTableRow Read(TableManager manager, int templateId) =>
        new(manager.Table(KnownTableIds.Item).Row(templateId));

    private static string OrZero(string raw) => string.IsNullOrWhiteSpace(raw) ? "0" : raw;
}

public readonly record struct ItemUseTableRow(LoadedTableRow Row)
{
    public int UseType => TableReader.ParseInt(Row.Cells[1]);
    public int Parameter => TableReader.ParseInt(Row.Cells[2]);
    public bool KeepItem => TableReader.ParseInt(OrZero(Row.Cells[10])) == 1;
    public int? CastSeconds => string.IsNullOrWhiteSpace(Row.Cells[11]) ? null : TableReader.ParseInt(Row.Cells[11]);
    public int Animation => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[12]) ? "33" : Row.Cells[12]);
    public int RequiredCamp => TableReader.ParseInt(OrZero(Row.Cells[16]));
    public int MaxLevel => TableReader.ParseInt(OrZero(Row.Cells[17]));
    public int[] ExcludedScenes => TableReader.ParseIntArray(Row.Cells[18]);
    public int[] IncludedScenes => TableReader.ParseIntArray(Row.Cells[19]);

    public bool HasUnsupportedExtraColumns()
    {
        for (int i = 3; i < 10; i++)
            if (!string.IsNullOrWhiteSpace(Row.Cells[i])) return true;
        for (int i = 13; i < 16; i++)
            if (!string.IsNullOrWhiteSpace(Row.Cells[i])) return true;
        return false;
    }

    public static ItemUseTableRow Read(TableManager manager, int useId) =>
        new(manager.Table(KnownTableIds.ItemUse).Row(useId));

    private static string OrZero(string raw) => string.IsNullOrWhiteSpace(raw) ? "0" : raw;
}

public readonly record struct GiftPackageTableRow(LoadedTableRow Row)
{
    public (int Template, int Count)[]? ReadFixedRewards()
    {
        if (Row.Cells.Length < 5 || !string.IsNullOrWhiteSpace(Row.Cells[4]))
            return null;

        int[] values = TableReader.ParseIntArray(Row.Cells[2]);
        if (values.Length == 0 || values.Length % 2 != 0 ||
            TableReader.ParseInt(Row.Cells[3]) != values.Length / 2 ||
            values.Any(value => value is < 1 or > ushort.MaxValue))
            return null;

        return values.Chunk(2).Select(pair => (pair[0], pair[1])).ToArray();
    }
}

public readonly record struct SkillGroupRow(LoadedTableRow Row)
{
    public int[] MethodIds => TableReader.ParseIntArray(Row.Cells[2]);
    public int CooldownSeconds => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[20]) ? "0" : Row.Cells[20]);
    public float RangeYards => TableReader.ParseFloat(string.IsNullOrWhiteSpace(Row.Cells[21]) ? "0" : Row.Cells[21]);

    public static SkillGroupRow Read(TableManager manager, int tableId, int skillId) =>
        new(manager.Table(tableId).Row(skillId));
}

public readonly record struct StateGroupRow(LoadedTableRow Row)
{
    public int[] ChildIds => TableReader.ParseIntArray(Row.Cells[3]);
    public int Category => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[4]) ? "0" : Row.Cells[4]);
    public int Family => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[6]) ? "0" : Row.Cells[6]);
    public int Strength => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[8]) ? "0" : Row.Cells[8]);
    public bool IsStackableFlag => Row.Cells[13] == "1";
    public int[] BeforeTransitions => TableReader.ParseIntArray(Row.Cells[14]);
    public int[] AfterTransitions => TableReader.ParseIntArray(Row.Cells[15]);
    public int Marker => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[16]) ? "0" : Row.Cells[16]);
    public int CallbackScriptId => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[17]) ? "0" : Row.Cells[17]);
    public bool BreaksOnHit => Row.Cells.Length > 20 && TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[20]) ? "0" : Row.Cells[20]) > 0;

    public static StateGroupRow Read(TableManager manager, int groupId) =>
        new(manager.Table(KnownTableIds.StateGroup).Row(groupId));
}

public readonly record struct StateDataRow(LoadedTableRow Row)
{
    public int DurationSeconds => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[2]) ? "0" : Row.Cells[2]);
    public int TraitId => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[3]) ? "0" : Row.Cells[3]);
    public int Amount => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[4]) ? "0" : Row.Cells[4]);
    public string ModifierSpec => Row.Cells.Length > 8 ? Row.Cells[8] : "";
    public int IntervalSeconds => Row.Cells.Length > 10 ? TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[10]) ? "0" : Row.Cells[10]) : 0;
    public bool IsPercent => Row.Cells.Length > 12 && Row.Cells[12] == "1";
    public int HealthDelta => Row.Cells.Length > 13 ? TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[13]) ? "0" : Row.Cells[13]) : 0;
    public int ManaDelta => Row.Cells.Length > 14 ? TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[14]) ? "0" : Row.Cells[14]) : 0;
    public int StaminaDelta => Row.Cells.Length > 16 ? TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[16]) ? "0" : Row.Cells[16]) : 0;
    public int PulsePercent => HealthDelta;

    public static StateDataRow Read(TableManager manager, int childId) =>
        new(manager.Table(KnownTableIds.StateData).Row(childId));
}

public readonly record struct StateTraitRow(LoadedTableRow Row)
{
    public int CellInt(int col) => col < Row.Cells.Length && !string.IsNullOrWhiteSpace(Row.Cells[col])
        ? TableReader.ParseInt(Row.Cells[col])
        : 0;

    public bool ForbidsPhysical => CellInt(2) != 0;
    public bool ForbidsSpell => CellInt(3) != 0;
    public bool IgnoresPhysical => CellInt(4) != 0;
    public bool IgnoresSpell => CellInt(5) != 0;
    public bool RejectsImpact => CellInt(6) != 0;
    public bool BlocksCast => CellInt(7) != 0 || CellInt(9) != 0;
    public bool BlocksMotion => CellInt(8) != 0 || CellInt(9) != 0;
    public bool IsShieldFlag => CellInt(13) == 1;
    public int ExclusionSpec => CellInt(17);
    public int FearSteps => CellInt(24);
    public int ImmuneCategory => CellInt(29);
    public bool ResistsPosture => CellInt(31) != 0;

    public static StateTraitRow Read(TableManager manager, int traitId) =>
        new(manager.Table(KnownTableIds.StateTrait).Row(traitId));
}

public readonly record struct StateBindingRow(LoadedTableRow Row)
{
    public int[] StateGroups => TableReader.ParseIntArray(Row.Cells.Length > 2 ? Row.Cells[2] : "");

    public static StateBindingRow Read(TableManager manager, int bindingId) =>
        new(manager.Table(KnownTableIds.StateBinding).Row(bindingId));
}

public readonly record struct MethodUnitRow(LoadedTableRow Row, int TriggerBankTableId)
{
    public int UnitId => TableReader.ParseInt(Row.Cells[1]);
    public int[] EventIds => TableReader.ParseIntArray(Row.Cells.Length > 2 ? Row.Cells[2] : "");
    public string Kind => Row.Cells.Length > 3 ? Row.Cells[3] : "";
    public int LifetimeFrames => Row.Cells.Length > 4 ? TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[4]) ? "0" : Row.Cells[4]) : 0;
    public float Speed => Row.Cells.Length > 8 ? TableReader.ParseFloat(string.IsNullOrWhiteSpace(Row.Cells[8]) ? "0" : Row.Cells[8]) : 0f;

    public static MethodUnitRow Resolve(TableManager manager, int unitId)
    {
        foreach (int bank in KnownTableIds.MethodUnitBanks)
        {
            if (!manager.Tables.TryGetValue(bank, out var table)) continue;
            if (table.ByKey.TryGetValue(unitId, out var row))
                return new MethodUnitRow(row, bank + 1);
        }
        throw new KeyNotFoundException($"unknown method unit: {unitId}");
    }
}

public readonly record struct NpcTemplateRow(LoadedTableRow Row)
{
    public string Name => Row.Cells[0];
    public int FightId => TableReader.ParseInt(Row.Cells[4]);
    public int AppearanceId => TableReader.ParseInt(Row.Cells[5]);

    public static NpcTemplateRow Read(TableManager manager, int templateId) =>
        new(manager.Table(KnownTableIds.NpcTemplate).Row(templateId));
}

public readonly record struct NpcFightRow(LoadedTableRow Row)
{
    public int Level => TableReader.ParseInt(Row.Cells[1]);
    public int MaxHealth => TableReader.ParseInt(Row.Cells[24]);

    public static NpcFightRow Read(TableManager manager, int fightId) =>
        new(manager.Table(KnownTableIds.NpcFight).Row(fightId));
}

public readonly record struct DropTableRow(LoadedTableRow Row)
{
    public IReadOnlyList<(int TemplateId, int Quantity)> Roll(Func<int, int> draw)
    {
        var cells = Row.Cells;
        var results = new List<(int, int)>();
        for (int i = 1; i < cells.Length; i++)
        {
            if (string.IsNullOrWhiteSpace(cells[i])) continue;
            if (cells[i].Contains('*'))
            {
                var pairs = TableReader.ParseIntArray(cells[i]);
                for (int j = 0; j + 1 < pairs.Length; j += 2)
                {
                    int chance = pairs[j];
                    int item = pairs[j + 1];
                    if (item > 0 && chance > 0 && draw(10000) < chance)
                    {
                        results.Add((item, 1));
                    }
                }
            }
            else if (i + 1 < cells.Length && !cells[i + 1].Contains('*'))
            {
                int item = TableReader.ParseInt(cells[i]);
                int chance = TableReader.ParseInt(string.IsNullOrWhiteSpace(cells[i + 1]) ? "0" : cells[i + 1]);
                if (item > 0 && chance > 0 && draw(10000) < chance)
                {
                    results.Add((item, 1));
                }
                i++;
            }
        }
        return results;
    }

    public static DropTableRow Read(TableManager manager, int dropTableId) =>
        new(manager.Table(KnownTableIds.Drop).Row(dropTableId));
}

public readonly record struct AnimationTableRow(LoadedTableRow Row)
{
    public int ActingSkill => Row.Cells.Length > 6 && !string.IsNullOrWhiteSpace(Row.Cells[6])
        ? TableReader.ParseInt(Row.Cells[6])
        : 0;

    public static AnimationTableRow Read(TableManager manager, int animationId) =>
        new(manager.Table(KnownTableIds.Animation).Row(animationId));
}

public readonly record struct LevelTableRow(LoadedTableRow Row)
{
    public int LevelCap => TableReader.ParseInt(Row.Cells[1]);
    public int ExperienceCap => TableReader.ParseInt(Row.Cells[3]);
    public int BaseHealth => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[7]) ? "100" : Row.Cells[7]);
    public int BaseMana => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[8]) ? "100" : Row.Cells[8]);

    public static LevelTableRow Read(TableManager manager, int level) =>
        new(manager.Table(KnownTableIds.Level).Row(level));
}

public readonly record struct ScriptRegistryRow(LoadedTableRow Row)
{
    public string ScriptKey => Row.Cells[2];

    public static ScriptRegistryRow Read(TableManager manager, int scriptId) =>
        new(manager.Table(KnownTableIds.ScriptRegistry).Row(scriptId));
}

public readonly record struct RideLinkRow(LoadedTableRow Row)
{
    public int[] AllowedRoles => TableReader.ParseIntArray(Row.Cells[18]);

    public static RideLinkRow Read(TableManager manager, int connectionId) =>
        new(manager.Table(KnownTableIds.RideLink).Row(connectionId));
}

public readonly record struct RideTableRow(LoadedTableRow Row)
{
    public int ConnectionId => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[4]) ? "0" : Row.Cells[4]);
    public int[] PassengerLinks => TableReader.ParseIntArray(Row.Cells[5]);
    public int MaxSeats => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[6]) ? "0" : Row.Cells[6]);
    public bool DismountOnHit => Row.Cells[8] == "1";
    public bool HasStudiedFlag => Row.Cells.Length > 36 && TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[36]) ? "0" : Row.Cells[36]) != 0;

    public int[] FixedSkills
    {
        get
        {
            var list = new List<int>();
            for (int i = 0; i < 10 && 16 + i < Row.Cells.Length; i++)
            {
                string val = Row.Cells[16 + i];
                if (string.IsNullOrWhiteSpace(val) && i > 0) break;
                int id = TableReader.ParseInt(string.IsNullOrWhiteSpace(val) ? "0" : val);
                if (id != 0) list.Add(id);
            }
            return list.ToArray();
        }
    }

    public static RideTableRow Read(TableManager manager, int rideId) =>
        new(manager.Table(KnownTableIds.Ride).Row(rideId));
}

public readonly record struct CareerTableRow(LoadedTableRow Row)
{
    public int[] InitialSkills => TableReader.ParseIntArray(Row.Cells.Length > 2 ? Row.Cells[2] : "");
    public string StarterSpellsRaw => Row.Cells.Length > 14 ? Row.Cells[14].Trim() : "";
    public int CellInt(int column) => TableReader.ParseInt(column < Row.Cells.Length && !string.IsNullOrWhiteSpace(Row.Cells[column]) ? Row.Cells[column] : "0");

    public static CareerTableRow Read(TableManager manager, int careerId) =>
        new(manager.Table(KnownTableIds.Career).Row(careerId));
}

public readonly record struct BoxTableRow(LoadedTableRow Row)
{
    public int Capacity => TableReader.ParseInt(Row.Cells[3]);

    public static BoxTableRow Read(TableManager manager, int boxId) =>
        new(manager.Table(KnownTableIds.Box).Row(boxId));
}

public readonly record struct ModelTableRow(LoadedTableRow Row)
{
    public int CellInt(int column) => TableReader.ParseInt(column < Row.Cells.Length && !string.IsNullOrWhiteSpace(Row.Cells[column]) ? Row.Cells[column] : "0");

    public static ModelTableRow Read(TableManager manager, int modelId) =>
        new(manager.Table(KnownTableIds.Model).Row(modelId));
}
