using Server;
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

    public IReadOnlyList<WorldDelivery> Accept(OnlinePlayer player, ushort id)
    {
        var snapshot = storage.ReadCharacter(player.AccountId, player.CharacterId);
        using var lease = OpenRules();
        var rules = RulesFor(lease);
        if (rules.Find(id) is not { } rule || snapshot == null ||
            !rules.CanAccept(rule, snapshot.Save, player.SceneId, player.Appearance.Level)) return [];
        var units = SavedQuests.ReadUnits(snapshot.Save);
        ulong unitId = checked(++nextId);
        while (units.Values.Any(unit => unit.OnlyId == unitId)) unitId = checked(++nextId);
        var updated = SavedQuests.AppendUnit(SavedQuests.UpdateStatus(snapshot.Save, id, 2), id, unitId, 0);
        storage.UpdateCharacter(snapshot, updated);
        return [new(player, new QuestEntry(id)), new(player, new QuestStatus(id, 2))];
    }

    public IReadOnlyList<WorldDelivery> Complete(OnlinePlayer player, ushort id)
    {
        var snapshot = storage.ReadCharacter(player.AccountId, player.CharacterId);
        using var lease = OpenRules();
        var rules = RulesFor(lease);
        if (rules.Find(id) is not { } rule || snapshot == null || !rules.CanComplete(rule, snapshot.Save, player.SceneId))
            return [];
        var (updated, attributes) = OnlineQuestRules.Complete(rule, snapshot.Save);
        storage.UpdateCharacter(snapshot, updated);
        var result = new List<WorldDelivery> { new(player, new QuestEntry(id, 0xff)), new(player, new QuestStatus(id, 1)) };
        result.AddRange(attributes.Select(entry => new WorldDelivery(player, new PlayerAttribute((ushort)entry.Key, entry.Value))));
        return result;
    }

    internal void RecordKill(OnlinePlayer player, OnlineNpc npc)
    {
        using var lease = OpenRules();
        var rules = RulesFor(lease).ForKill(npc.TemplateId, npc.SceneId).ToArray();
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
