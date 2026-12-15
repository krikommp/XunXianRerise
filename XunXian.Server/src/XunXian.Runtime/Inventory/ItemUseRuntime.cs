using System.Buffers.Binary;
using Server;
using XunXian.Gameplay.Inventory;
using XunXian.Persistence;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Scripting.Compiler;
using XunXian.Scripting.Registration;
using XunXian.Scripting.Vm;

namespace XunXian.Runtime.Inventory;

public sealed record PendingItemUse(
    ulong ItemId,
    ushort Template,
    int Animation,
    int Steps,
    bool KeepItem,
    int ExperienceGrant = 0,
    int ActingSkill = 0);

public sealed record ItemUseFinishResult(byte[] SaveBlob, IReadOnlyList<byte[]> Packets);

public sealed class ItemUseRuntime
{
    public const int LevelTable = 32;
    public const int ExperienceAttribute = 41;
    public const int GiftScriptId = 1311;
    public const int SuccessTemp = 48;
    public const int MainBag = 1;
    public const int LogicStepMs = 40;

    private readonly TableManager manager;
    private readonly int instance;
    private readonly string scriptKey;
    private readonly PixelProgram program;

    public Func<int, int, int, int, int, bool, (int Experience, int Remaining)?>? PrepareExperienceItem { get; set; }

    public ItemUseRuntime(WorldResourceSnapshot world, int instance)
    {
        manager = world.Main.Manager;
        this.instance = instance;

        var registry = manager.Table(KnownTableIds.ScriptRegistry);
        scriptKey = registry.Row(GiftScriptId).Cells[2];
        var reg = new ScriptRegistration(registry, world.Scripts);
        var binding = reg.QueryBinding(scriptKey, 13);
        if (binding == null || binding.SourcePaths.Length == 0)
        {
            throw new InvalidOperationException("unable to bind the configured gift Item_Use callback");
        }
        var prep = PixelScriptPreprocessor.Preprocess(p => world.Scripts[p].Text, binding.SourcePaths[0]);
        program = PixelScriptParser.Parse(prep.Source);
    }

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
            manager.Table(KnownTableIds.GiftPackage).Row(unit.Template);
        }
        else if (useType == 27 && parameter > 0 && PrepareExperienceItem != null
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
        var animationCells = manager.Table(KnownTableIds.Animation).Row(animation).Cells;
        int actingSkill = animationCells.Length > 6 && !string.IsNullOrWhiteSpace(animationCells[6])
            ? TableReader.ParseInt(animationCells[6])
            : 0;
        int steps = Math.Max(3, use.CastSeconds * (1000 / LogicStepMs));
        if (steps > 65535)
            return null;

        bool keepItem = use.KeepItem;
        return new PendingItemUse(unit.Id, unit.Template, animation, steps, keepItem, experienceGrant, actingSkill);
    }

    public ItemUseFinishResult? Finish(byte[] save, PendingItemUse pending, int playerId, int sceneId, long now)
    {
        var (units, capacities) = SavedInventory.Read(save);
        if (!units.TryGetValue(pending.ItemId, out var unit))
            return null;

        if (Begin(save, unit.Position, sceneId) != pending)
            return null;

        var packets = new List<byte[]>();
        int count = unit.Quantity;
        int remaining;

        if (pending.ExperienceGrant > 0)
        {
            if (PrepareExperienceItem == null) return null;
            var atbs = PlayerAttributes.Read(save);
            var levelRow = manager.Table(KnownTableIds.Level).Row(atbs[PlayerAttributeIds.Level]).Cells;
            var result = PrepareExperienceItem(
                atbs.GetValueOrDefault(ExperienceAttribute, 0),
                pending.ExperienceGrant,
                TableReader.ParseInt(levelRow[3]),
                TableReader.ParseInt(levelRow[1]),
                count,
                pending.KeepItem);
            if (!result.HasValue)
                return null;

            (int experience, remaining) = result.Value;
            save = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [ExperienceAttribute] = experience });
            packets.Add(EncodePlayerAttribute(ExperienceAttribute, experience));
        }
        else
        {
            var host = new WorldScriptHost(
                tables: manager,
                currentScriptKey: scriptKey,
                currentScriptId: GiftScriptId);
            host.EnsureScene(instance);
            var player = host.EnsurePlayer(playerId);
            PixelScriptVm.Execute(program, "Item_Use", [instance, playerId, unit.Template, 0L, 0L], host);
            if (player.DwordTemp.GetValueOrDefault(SuccessTemp, 0) != 1)
                return null;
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
                packets.Add(GiftPackets.Quantity(nextUnit));
            }
            else
            {
                removed.Add(unit.Id);
                packets.Add(BuildClearSlotPacket(unit.Position));
            }
            packets.Add(BuildConsumeNoticePacket(unit.Template, count - remaining, 7));
        }

        var finalBlob = SavedInventory.Update(save, updated, removed: removed);
        return new ItemUseFinishResult(finalBlob, packets);
    }

    public static byte[] EncodePlayerAttribute(int attributeId, int value)
    {
        var buf = new byte[10];
        buf[0] = 0x71;
        buf[1] = 0x09;
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(2, 4), attributeId);
        BinaryPrimitives.WriteInt32LittleEndian(buf.AsSpan(6, 4), value);
        return buf;
    }

    private static byte[] BuildClearSlotPacket(ushort position)
    {
        var buf = new byte[5];
        buf[0] = 0x71;
        buf[1] = 0xCC;
        buf[2] = 1;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(3, 2), position);
        return buf;
    }

    private static byte[] BuildConsumeNoticePacket(ushort template, int count, byte notice)
    {
        var buf = new byte[8];
        buf[0] = 0x71;
        buf[1] = 0xCC;
        buf[2] = 5;
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(3, 2), template);
        BinaryPrimitives.WriteUInt16LittleEndian(buf.AsSpan(5, 2), (ushort)count);
        buf[7] = notice;
        return buf;
    }
}
