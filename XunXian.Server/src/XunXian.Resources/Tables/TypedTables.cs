namespace XunXian.Resources.Tables;

public static class KnownTableIds
{
    public const int Level = 32;
    public const int Item = 41;
    public const int ItemUse = 43;
    public const int Animation = 63;
    public const int NpcTemplate = 82;
    public const int RideLink = 84;
    public const int Ride = 85;
    public const int NpcFight = 88;
    public const int Drop = 118;
    public const int ScriptRegistry = 149;
    public const int StateTrait = 203;
    public const int StateData = 204;
    public const int StateGroup = 205;
    public const int StateBinding = 208;
    public const int GiftPackage = 966;
}

public readonly record struct ItemTableRow(LoadedTableRow Row)
{
    public int MinLevel => TableReader.ParseInt(OrZero(Row.Cells[11]));
    public int UseId => TableReader.ParseInt(OrZero(Row.Cells[30]));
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
    public int CastSeconds => TableReader.ParseInt(OrZero(Row.Cells[11]));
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
    public int Family => TableReader.ParseInt(Row.Cells[6]);
    public bool IsStackableFlag => Row.Cells[13] == "1";
    public int[] BeforeTransitions => TableReader.ParseIntArray(Row.Cells[14]);
    public int[] AfterTransitions => TableReader.ParseIntArray(Row.Cells[15]);
    public int Marker => TableReader.ParseInt(string.IsNullOrWhiteSpace(Row.Cells[16]) ? "0" : Row.Cells[16]);

    public static StateGroupRow Read(TableManager manager, int groupId) =>
        new(manager.Table(KnownTableIds.StateGroup).Row(groupId));
}

public readonly record struct StateDataRow(LoadedTableRow Row)
{
    public int DurationSeconds => TableReader.ParseInt(Row.Cells[2]);
    public int TraitId => TableReader.ParseInt(Row.Cells[3]);
    public int Amount => TableReader.ParseInt(Row.Cells[4]);
    public int PulsePercent => TableReader.ParseInt(Row.Cells[13]);

    public static StateDataRow Read(TableManager manager, int childId) =>
        new(manager.Table(KnownTableIds.StateData).Row(childId));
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
        for (int i = 1; i + 1 < cells.Length; i += 2)
        {
            if (string.IsNullOrWhiteSpace(cells[i])) continue;
            int item = TableReader.ParseInt(cells[i]);
            int chance = TableReader.ParseInt(string.IsNullOrWhiteSpace(cells[i + 1]) ? "0" : cells[i + 1]);
            if (item > 0 && chance > 0 && draw(10000) < chance)
            {
                results.Add((item, 1));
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
