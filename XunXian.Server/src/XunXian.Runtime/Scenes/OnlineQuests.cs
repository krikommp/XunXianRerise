using Server;
using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Scripting.Modules;

namespace XunXian.Runtime.Scenes;

public sealed class OnlineQuests(OfflineControlPlane storage, WorldModules modules)
{
    private ulong nextId;
    public OnlineQuestRules Rules { get; set; } = new([]);
    public string? ModuleId { get; set; }

    private ModuleLease? OpenRules() => ModuleId == null ? null : modules.Acquire(ModuleId);

    private OnlineQuestRules RulesFor(ModuleLease? lease) => lease != null && lease.Manifest.Domain == ModuleDomain.Quest &&
        lease.Module is IQuestRuleProvider provider ? provider.Rules : Rules;

    internal static CharacterQuests CurrentQuests(OnlinePlayer player, CharacterSnapshot snapshot)
    {
        var persisted = snapshot.Quests ?? CharacterQuests.Empty;
        var flags = new Dictionary<ushort, byte>(persisted.Flags);
        var active = persisted.Active.ToDictionary(entry => entry.Key, entry => QuestSaveCodec.CloneUnit(entry.Value));
        if (player.ActiveQuests is { } inMemory)
            foreach (var (id, unit) in inMemory)
                if (active.ContainsKey(id)) active[id] = QuestSaveCodec.CloneUnit(unit);
        return new(flags, active);
    }

    public IReadOnlyList<WorldDelivery> Accept(OnlinePlayer player, ushort id)
    {
        var snapshot = storage.ReadCharacter(player.AccountId, player.CharacterId);
        using var lease = OpenRules();
        var rules = RulesFor(lease);
        if (rules.Find(id) is not { } rule || snapshot == null) return [];
        if (storage.UsesDatabase)
        {
            var quests = CurrentQuests(player, snapshot);
            if (!rules.CanAccept(rule, quests, player.SceneId, player.Appearance.Level)) return [];
            ulong unitId = AllocateUnitId(quests.Active.Values);
            var flags = new Dictionary<ushort, byte>(quests.Flags) { [id] = 2 };
            var active = new Dictionary<ushort, SavedQuestUnit>(quests.Active) { [id] = new(0, 0, id, unitId, new ushort[4]) };
            var updatedQuests = new CharacterQuests(flags, active);
            storage.UpdateCharacter(snapshot, snapshot.Save, quests: updatedQuests);
            player.LoadQuests(updatedQuests);
        }
        else
        {
            if (!rules.CanAccept(rule, snapshot.Save, player.SceneId, player.Appearance.Level)) return [];
            var units = SavedQuests.ReadUnits(snapshot.Save);
            ulong unitId = checked(++nextId);
            while (units.Values.Any(unit => unit.OnlyId == unitId)) unitId = checked(++nextId);
            var updated = SavedQuests.AppendUnit(SavedQuests.UpdateStatus(snapshot.Save, id, 2), id, unitId, 0);
            storage.UpdateCharacter(snapshot, updated);
        }
        return [new(player, new QuestEntry(id)), new(player, new QuestStatus(id, 2))];
    }

    private ulong AllocateUnitId(IEnumerable<SavedQuestUnit> units)
    {
        ulong unitId = checked(++nextId);
        while (units.Any(unit => unit.OnlyId == unitId)) unitId = checked(++nextId);
        return unitId;
    }

    public IReadOnlyList<WorldDelivery> Complete(OnlinePlayer player, ushort id)
    {
        var snapshot = storage.ReadCharacter(player.AccountId, player.CharacterId);
        using var lease = OpenRules();
        var rules = RulesFor(lease);
        if (rules.Find(id) is not { } rule || snapshot == null) return [];
        IReadOnlyDictionary<int, int> attributes;
        if (storage.UsesDatabase)
        {
            var quests = CurrentQuests(player, snapshot);
            if (!rules.CanComplete(rule, quests, player.SceneId)) return [];
            var materialized = storage.Materialize(snapshot);
            var (updatedSave, updatedQuests, rewards) = OnlineQuestRules.Complete(rule, materialized, quests);
            storage.UpdateCharacter(snapshot, updatedSave, quests: updatedQuests);
            player.LoadQuests(updatedQuests);
            attributes = rewards;
        }
        else
        {
            if (!rules.CanComplete(rule, snapshot.Save, player.SceneId)) return [];
            var (updated, rewards) = OnlineQuestRules.Complete(rule, snapshot.Save);
            storage.UpdateCharacter(snapshot, updated);
            attributes = rewards;
        }
        var result = new List<WorldDelivery> { new(player, new QuestEntry(id, 0xff)), new(player, new QuestStatus(id, 1)) };
        result.AddRange(attributes.Select(entry => new WorldDelivery(player, new PlayerAttribute((ushort)entry.Key, entry.Value))));
        return result;
    }

    internal void RecordKill(OnlinePlayer player, OnlineNpc npc)
    {
        using var lease = OpenRules();
        var rules = RulesFor(lease).ForKill(npc.TemplateId, npc.SceneId).ToArray();
        if (storage.UsesDatabase)
        {
            if (player.ActiveQuests is not { } inMemory) return;
            foreach (var rule in rules)
            {
                if (inMemory.TryGetValue(rule.Id, out var unit) && unit.Progress[0] < rule.KillCount)
                {
                    var progress = (ushort[])unit.Progress.Clone();
                    progress[0]++;
                    inMemory[rule.Id] = unit with { Progress = progress };
                }
            }
            return;
        }
        if (rules.Length == 0 || storage.ReadCharacter(player.AccountId, player.CharacterId) is not { } snapshot) return;
        var current = snapshot.Save;
        var active = SavedQuests.ReadUnits(current);
        foreach (var rule in rules)
        {
            if (active.TryGetValue(rule.Id, out var unit) && unit.Progress[0] < rule.KillCount)
                current = SavedQuests.UpdateProgress(current, rule.Id, 0, unit.Progress[0] + 1);
        }
        if (!ReferenceEquals(current, snapshot.Save)) storage.UpdateCharacter(snapshot, current);
    }
}
