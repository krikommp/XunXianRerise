using XunXian.Persistence;

namespace Server;

public sealed record QuestRule(ushort Id, int MinimumLevel = 1, ushort? Scene = null,
    ushort[]? Prerequisites = null, int? KillTemplate = null, ushort KillCount = 0,
    int Experience = 0, int Money = 0, int[]? Skills = null);

public interface IQuestRuleProvider
{
    OnlineQuestRules Rules { get; }
}

public sealed class OnlineQuestRules
{
    private readonly Dictionary<ushort, QuestRule> rules;
    public OnlineQuestRules(IEnumerable<QuestRule> definitions)
    {
        rules = definitions.ToDictionary(rule => rule.Id);
        if (rules.Values.Any(rule => rule.Id is 0 or >= QuestSaveCodec.MaxQuestCount || rule.MinimumLevel <= 0 ||
            rule.Scene == 0 || rule.Experience < 0 || rule.Money < 0 || rule.KillTemplate <= 0 ||
            (rule.KillCount == 0) != (rule.KillTemplate == null) ||
            (rule.Prerequisites ?? []).Any(id => id == rule.Id || !rules.ContainsKey(id)) ||
            (rule.Skills ?? []).Any(id => id <= 0)))
            throw new InvalidDataException("invalid quest configuration");
    }

    public QuestRule? Find(ushort id) => rules.GetValueOrDefault(id);

    public bool CanAccept(QuestRule rule, byte[] save, int scene, int level) =>
        SavedQuests.ReadStatus(save, rule.Id) == 0 && level >= rule.MinimumLevel &&
        (rule.Scene == null || rule.Scene == scene) &&
        (rule.Prerequisites ?? []).All(id => SavedQuests.ReadStatus(save, id) == 1);

    public bool CanAccept(QuestRule rule, CharacterQuests quests, int scene, int level) =>
        quests.StatusOf(rule.Id) == 0 && level >= rule.MinimumLevel &&
        (rule.Scene == null || rule.Scene == scene) &&
        (rule.Prerequisites ?? []).All(id => quests.StatusOf(id) == 1);

    public IEnumerable<QuestRule> ForKill(int template, int scene) => rules.Values
        .Where(rule => rule.KillTemplate == template && (rule.Scene == null || rule.Scene == scene));

    public bool CanComplete(QuestRule rule, byte[] save, int scene) =>
        (rule.Scene == null || rule.Scene == scene) && SavedQuests.ReadStatus(save, rule.Id) == 2 &&
        SavedQuests.ReadUnits(save).TryGetValue(rule.Id, out var active) && active.Progress[0] >= rule.KillCount;

    public bool CanComplete(QuestRule rule, CharacterQuests quests, int scene) =>
        (rule.Scene == null || rule.Scene == scene) && quests.StatusOf(rule.Id) == 2 &&
        quests.Active.TryGetValue(rule.Id, out var active) && active.Progress[0] >= rule.KillCount;

    public static (byte[] Save, IReadOnlyDictionary<int, int> Attributes) Complete(QuestRule rule, byte[] save)
    {
        var updated = RewardAttributes(rule, save);
        save = SavedQuests.RemoveUnit(SavedQuests.UpdateStatus(save, rule.Id, 1), rule.Id);
        return (ApplyRewards(rule, save, updated), updated);
    }

    public static (byte[] Save, CharacterQuests Quests, IReadOnlyDictionary<int, int> Attributes) Complete(
        QuestRule rule, byte[] baseSave, CharacterQuests quests)
    {
        var updated = RewardAttributes(rule, baseSave);
        var active = new Dictionary<ushort, SavedQuestUnit>(quests.Active);
        if (!active.Remove(rule.Id)) throw new InvalidDataException("QUEST_NOT_ACTIVE");
        var flags = new Dictionary<ushort, byte>(quests.Flags) { [rule.Id] = 1 };
        return (ApplyRewards(rule, baseSave, updated), new(flags, active), updated);
    }

    private static Dictionary<int, int> RewardAttributes(QuestRule rule, byte[] save)
    {
        var attrs = PlayerAttributes.Read(save);
        var updated = new Dictionary<int, int>();
        if (rule.Experience > 0)
            updated.Add(PlayerAttributeIds.Experience, checked(attrs.GetValueOrDefault(PlayerAttributeIds.Experience) + rule.Experience));
        if (rule.Money > 0)
            updated.Add(PlayerAttributeIds.Money, checked(attrs.GetValueOrDefault(PlayerAttributeIds.Money) + rule.Money));
        return updated;
    }

    private static byte[] ApplyRewards(QuestRule rule, byte[] save, Dictionary<int, int> updated)
    {
        if (updated.Count != 0) save = SavedPlayerState.UpdateAttributes(save, updated);
        if (rule.Skills is { Length: > 0 }) save = SavedSkills.GrantPlayerSkills(save, rule.Skills).Blob;
        return save;
    }
}
