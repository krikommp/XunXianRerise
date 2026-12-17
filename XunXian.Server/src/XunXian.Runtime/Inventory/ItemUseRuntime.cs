using XunXian.Protocol;
using Server;
using XunXian.Gameplay.Inventory;
using XunXian.Persistence;
using XunXian.Resources.Tables;

namespace XunXian.Runtime.Inventory;

public sealed record PendingItemUse(
    ulong ItemId,
    ushort Template,
    ushort Position,
    ushort Animation,
    ushort Steps,
    bool KeepItem,
    int ExperienceGrant = 0,
    int ActingSkill = 0);

public sealed record ItemUseFinishResult(byte[] SaveBlob, IReadOnlyList<ServerMessage> Messages);

public sealed class ItemUseRuntime
{
    public const int GiftScriptId = 1311;
    public const int MainBag = 1;
    public const int LogicStepMs = 40;

    public static IReadOnlyList<int> TableIds { get; } =
        [KnownTableIds.Level, KnownTableIds.ItemUse, KnownTableIds.Animation, KnownTableIds.GiftPackage];

    private readonly ResourceCatalog catalog;
    private readonly TableManager manager;

    public ItemUseRuntime(ResourceCatalog catalog, TableManager manager)
    {
        this.catalog = catalog;
        this.manager = manager;
    }

    internal static (int Experience, int Remaining)? PrepareExperienceItem(
        int current, int grant, int limit, int threshold, int count, bool retain)
    {
        long total = (long)current + grant;
        if (current < 0 || grant <= 0 || grant >= limit || count <= 0 || total >= threshold)
            return null;
        return ((int)total, count - (retain ? 0 : 1));
    }

    private (int Template, int Count)[]? GiftRewards(int template) =>
        new GiftPackageTableRow(manager.Table(KnownTableIds.GiftPackage).Row(template)).ReadFixedRewards();

    public PendingItemUse? Begin(byte[] save, ushort position, int sceneId)
    {
        var (units, capacities) = SavedInventory.Read(save);
        if (!InventoryRuntime.BagCellExists(position, capacities))
            return null;

        InventoryUnit? unit = null;
        foreach (var u in units.Values)
        {
            if (u.Position == position)
            {
                if (unit != null) return null;
                unit = u;
            }
        }
        if (unit == null || unit.Quantity == 0 || (unit.Flags & 0xF0) != 0)
            return null;

        var item = ItemTableRow.Read(manager, unit.Template);
        int useId = item.UseId;
        if (useId == 0)
            return null;

        var use = ItemUseTableRow.Read(manager, useId);
        if (use.HasUnsupportedExtraColumns())
            return null;

        int useType = use.UseType;
        int parameter = use.Parameter;
        int experienceGrant = 0;
        if (useType == 3 && parameter == GiftScriptId)
        {
            if (GiftRewards(unit.Template) == null) return null;
        }
        else if (useType == 27 && parameter > 0
                 && item.BindingKind is 0 or 2)
        {
            experienceGrant = parameter;
        }
        else
        {
            return null;
        }

        var atbs = PlayerAttributes.Read(save);
        int level = atbs.GetValueOrDefault(PlayerAttributeIds.Level, 0);
        int minimum = item.MinLevel;
        int maximum = use.MaxLevel;
        int requiredCamp = use.RequiredCamp;
        var excluded = use.ExcludedScenes;
        var included = use.IncludedScenes;

        if (level < minimum || (maximum != 0 && level > maximum) || requiredCamp != 0
            || atbs.GetValueOrDefault(PlayerAttributeIds.Health, 1) <= 0 || excluded.Contains(sceneId)
            || (included.Length > 0 && !included.Contains(sceneId)))
        {
            return null;
        }

        int animation = use.Animation;
        int actingSkill = AnimationTableRow.Read(manager, animation).ActingSkill;
        long steps = Math.Max(3L, (long)use.CastSeconds * (1000 / LogicStepMs));
        if (animation is < 0 or > ushort.MaxValue || steps > ushort.MaxValue)
            return null;

        bool keepItem = use.KeepItem;
        return new PendingItemUse(unit.Id, unit.Template, position, (ushort)animation, (ushort)steps,
            keepItem, experienceGrant, actingSkill);
    }

    public ItemUseFinishResult? Finish(byte[] save, PendingItemUse pending, int sceneId, long now)
    {
        var (units, _) = SavedInventory.Read(save);
        if (!units.TryGetValue(pending.ItemId, out var unit))
            return null;

        if (Begin(save, pending.Position, sceneId) != pending)
            return null;

        var messages = new List<ServerMessage>();
        int count = unit.Quantity;
        int remaining = count - (pending.KeepItem ? 0 : 1);

        if (pending.ExperienceGrant > 0)
        {
            var atbs = PlayerAttributes.Read(save);
            var levelRow = LevelTableRow.Read(manager, atbs[PlayerAttributeIds.Level]);
            var result = PrepareExperienceItem(
                atbs.GetValueOrDefault(PlayerAttributeIds.Experience, 0),
                pending.ExperienceGrant,
                levelRow.ExperienceCap,
                levelRow.LevelCap,
                count,
                pending.KeepItem);
            if (!result.HasValue)
                return null;

            (int experience, remaining) = result.Value;
            save = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [PlayerAttributeIds.Experience] = experience });
            messages.Add(new LegacyPlayerAttribute(PlayerAttributeIds.Experience, experience));
        }
        else
        {
            var inventory = new GiftInventory(catalog, save, now);
            foreach (var reward in GiftRewards(unit.Template)!)
                if (!inventory.Add(reward.Template, reward.Count, MainBag, notice: 1))
                    return null;
            save = inventory.Save(save);
            messages.AddRange(inventory.Messages);
            // Rewards can stack onto the item being opened.
            unit = SavedInventory.Read(save).Units[unit.Id];
            count = unit.Quantity;
            remaining = count - (pending.KeepItem ? 0 : 1);
        }

        var updated = new List<InventoryUnit>();
        var removed = new List<ulong>();
        if (remaining != count)
        {
            if (remaining > 0)
            {
                var nextUnit = unit.WithQuantity((ushort)remaining);
                updated.Add(nextUnit);
                messages.Add(new InventoryQuantity(nextUnit.Position, nextUnit.Quantity));
            }
            else
            {
                removed.Add(unit.Id);
                messages.Add(new InventoryRemove(unit.Position));
            }
            messages.Add(new InventoryConsumed(unit.Template, (ushort)(count - remaining), 7));
        }

        var finalBlob = SavedInventory.Update(save, updated, removed: removed);
        return new ItemUseFinishResult(finalBlob, messages);
    }
}
