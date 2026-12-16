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
        if (rules.Values.Any(rule => rule.Id is 0 or >= 12800 || rule.MinimumLevel <= 0 ||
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

    public IEnumerable<QuestRule> ForKill(int template, int scene) => rules.Values
        .Where(rule => rule.KillTemplate == template && (rule.Scene == null || rule.Scene == scene));

    public bool CanComplete(QuestRule rule, byte[] save, int scene) =>
        (rule.Scene == null || rule.Scene == scene) && SavedQuests.ReadStatus(save, rule.Id) == 2 &&
        SavedQuests.ReadUnits(save).TryGetValue(rule.Id, out var active) && active.Progress[0] >= rule.KillCount;

    public static (byte[] Save, IReadOnlyDictionary<int, int> Attributes) Complete(QuestRule rule, byte[] save)
    {
        var attrs = PlayerAttributes.Read(save);
        var updated = new Dictionary<int, int>();
        if (rule.Experience > 0)
            updated.Add(PlayerAttributeIds.Experience, checked(attrs.GetValueOrDefault(PlayerAttributeIds.Experience) + rule.Experience));
        if (rule.Money > 0)
            updated.Add(PlayerAttributeIds.Money, checked(attrs.GetValueOrDefault(PlayerAttributeIds.Money) + rule.Money));
        save = SavedQuests.RemoveUnit(SavedQuests.UpdateStatus(save, rule.Id, 1), rule.Id);
        if (updated.Count != 0) save = SavedPlayerState.UpdateAttributes(save, updated);
        if (rule.Skills is { Length: > 0 }) save = SavedSkills.GrantPlayerSkills(save, rule.Skills).Blob;
        return (save, updated);
    }
}
