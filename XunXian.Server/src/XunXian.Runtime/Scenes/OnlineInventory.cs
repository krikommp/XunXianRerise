using Server;
using XunXian.Core;
using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.Inventory;

namespace XunXian.Runtime.Scenes;

public sealed partial class OnlineGame
{
    private readonly ItemUseRuntime? itemUse;

    public IReadOnlyList<WorldDelivery> MoveInventory(OnlinePlayer player, ushort source, ushort destination, double sight)
    {
        if (tables == null || !Registered(player) ||
            storage.ReadCharacter(player.AccountId, player.CharacterId) is not { } snapshot) return [];

        return MoveInventory(player, source, destination, sight, snapshot, storage.Materialize(snapshot));
    }

    public IReadOnlyList<WorldDelivery> DragInventory(OnlinePlayer player, ushort source, ushort destination, double sight)
    {
        var deliveries = MoveInventory(player, source, destination, sight);
        if (deliveries.Count != 0 || !Registered(player) ||
            source / InventoryRuntime.PositionStride != EquipmentRuntime.EquipBox) return deliveries;
        return [new(player, new InventoryUnlock(source)), new(player, new InventoryUnlock(destination))];
    }

    private IReadOnlyList<WorldDelivery> MoveInventory(OnlinePlayer player, ushort source, ushort destination, double sight,
        CharacterSnapshot snapshot, byte[] save)
    {
        const int equipmentStart = EquipmentRuntime.EquipBox * InventoryRuntime.PositionStride;
        bool equipment = source >= equipmentStart || destination >= equipmentStart ||
            destination < InventoryRuntime.PositionStride;
        var moved = equipment
            ? EquipmentRuntime.MoveSavedEquipment(tables!, save, source, destination)
            : SavedInventory.Move(save, source, destination, 0,
                template => InventoryRuntime.StackLimit(tables!(EquipmentRuntime.ItemTable, template)));
        if (moved == null) return [];

        var appearance = equipment ? ReadEquipmentAppearance(player, moved.Blob) : null;
        storage.UpdateCharacter(snapshot, moved.Blob);
        var deliveries = new List<WorldDelivery> { new(player, new InventoryRelocate(source, moved.Destination)) };
        if (appearance != null) UpdateEquipmentAppearance(player, appearance, sight, deliveries);
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> ToggleAvatar(OnlinePlayer player, ushort flag, double sight)
    {
        if (!Registered(player) || storage.ReadCharacter(player.AccountId, player.CharacterId) is not { } snapshot)
            return [];

        var save = storage.Materialize(snapshot);
        var unlocked = SavedPlayerState.UnlockedFlags(SaveDocument.Parse(save));
        bool enabled = !unlocked.Contains(flag);
        var updated = SavedPlayerState.UpdateBitFlags(save, new Dictionary<int, bool> { [flag] = enabled });
        var appearance = tables == null ? null : ReadEquipmentAppearance(player, updated);
        storage.UpdateCharacter(snapshot, updated);
        var deliveries = new List<WorldDelivery> { new(player, new PlayerBitFlag(flag, enabled)) };
        if (appearance != null) UpdateEquipmentAppearance(player, appearance, sight, deliveries, forceFirstSlot: true);
        return deliveries;
    }

    public IReadOnlyList<WorldDelivery> UseInventoryItem(OnlinePlayer player, ushort position,
        ushort target = 0, byte argument = 0, double sight = 60)
    {
        if (!Registered(player)) return [];

        var unlock = new WorldDelivery(player, new InventoryUnlock(position));
        if (target != 0 || argument != 0 || player.ItemUse != null ||
            player.CombatHealth <= 0 || player.Walk != null || player.OnlineCast != null || player.SkillApproach != null)
            return [unlock];

        try
        {
            if (storage.ReadCharacter(player.AccountId, player.CharacterId) is not { } snapshot)
                return [unlock];
            var save = storage.Materialize(snapshot);
            var inventory = SavedInventory.Read(save);
            if (tables != null && InventoryRuntime.BagCellExists(position, inventory.Capacities) &&
                inventory.Units.Values.FirstOrDefault(unit => unit.Position == position) is { } unit &&
                tables(EquipmentRuntime.ItemTable, unit.Template) is { } cells && EquipmentRuntime.CanEquipFromBag(cells))
                return [unlock, .. MoveInventory(player, position, EquipmentRuntime.EquipBox, sight, snapshot, save)];

            if (itemUse?.Begin(save, position, player.SceneId) is not { } pending) return [unlock];
            player.ItemUse = (pending, now() + pending.Steps * ItemUseRuntime.LogicStepMs / 1000.0);
            player.ItemUseSeed = pending.ActingSkill == 0
                ? 0
                : unchecked((uint)Random.Shared.NextInt64(1, long.MaxValue));
            var deliveries = new List<WorldDelivery> { new(player, new InventoryUseAnimation(pending.Animation, pending.Steps)), unlock };
            if (player.ItemUseSeed != 0)
            {
                var start = new SkillStart((ushort)player.AutoId, (ushort)pending.ActingSkill, 0, 0,
                    player.ItemUseSeed, player.Yaw, player.Position.X, player.Position.Z, player.AreaId);
                foreach (var peer in Peers(player).Where(peer => peer.InWorld &&
                    Vec3F.DistanceXZ(peer.Position, player.Position) <= sight))
                    deliveries.Add(new(peer, start));
            }
            return deliveries;
        }
        catch (Exception error) when (IsItemUseError(error))
        {
            Console.Error.WriteLine($"Item use could not start for character {player.CharacterId}: {error.Message}");
            return [unlock];
        }
    }

    private static bool IsItemUseError(Exception error) =>
        error is IOException or UnauthorizedAccessException or InvalidDataException or KeyNotFoundException
            or FormatException or OverflowException or IndexOutOfRangeException;

    private void CompleteInventoryUse(OnlinePlayer player, double time, List<WorldDelivery> deliveries)
    {
        if (itemUse == null || player.ItemUse is not { } pending || time < pending.Due) return;
        player.ItemUse = null;
        bool completed = false;
        try
        {
            if (player.CombatHealth > 0 &&
                storage.ReadCharacter(player.AccountId, player.CharacterId) is { } snapshot &&
                itemUse.Finish(storage.Materialize(snapshot), pending.Item, player.SceneId,
                    DateTimeOffset.UtcNow.ToUnixTimeSeconds(), player.MaxHealth, player.MaxMana) is { } finished)
            {
                storage.UpdateCharacter(snapshot, finished.SaveBlob);
                foreach (var message in finished.Messages)
                {
                    if (message is PlayerAttribute attribute)
                    {
                        if (attribute.Index == PlayerAttributeIds.Health) player.CombatHealth = attribute.Value;
                        if (attribute.Index == PlayerAttributeIds.Mana) player.CombatMana = attribute.Value;
                    }
                    deliveries.Add(new(player, message));
                }
                completed = true;
            }
        }
        catch (Exception error) when (IsItemUseError(error))
        {
            Console.Error.WriteLine($"Item use could not finish for character {player.CharacterId}: {error.Message}");
        }
        if (player.ItemUseSeed != 0)
        {
            var stop = new SkillStop((ushort)player.AutoId, player.Yaw, player.ItemUseSeed);
            foreach (var peer in Peers(player).Where(peer => peer.InWorld &&
                Vec3F.DistanceXZ(peer.Position, player.Position) <= 60))
                deliveries.Add(new(peer, stop));
            player.ItemUseSeed = 0;
        }
        deliveries.Add(new(player, new InventoryUseAnimation(pending.Item.Animation, completed ? (ushort)1 : (ushort)2)));
    }

    private static void InterruptInventoryUse(OnlinePlayer player, List<WorldDelivery> deliveries)
    {
        if (player.ItemUse is not { } pending) return;
        player.ItemUse = null;
        player.ItemUseSeed = 0;
        deliveries.Add(new(player, new InventoryUseAnimation(pending.Item.Animation, 2)));
    }

    private ushort[] ReadEquipmentAppearance(OnlinePlayer player, byte[] save) =>
        EquipmentAppearance.PlayerEquipmentAppearance(tables!, save, player.Appearance.Model & 0xffff);

    private void UpdateEquipmentAppearance(OnlinePlayer player, ushort[] appearance, double sight,
        List<WorldDelivery> deliveries, bool forceFirstSlot = false)
    {
        var previous = player.VisibleEquipment;
        player.VisibleEquipment = appearance;
        var scene = Peers(player).ToDictionary(peer => peer.AutoId);
        var nearby = SceneSight.Nearby(
            scene.Values.Select(peer => new SightSnapshotPeer(peer.CharacterId, peer.AutoId, peer.Position)),
            [], sight, new(player.CharacterId, player.AutoId, player.Position)).Single().NearbyPlayers;

        for (byte slot = 0; slot < appearance.Length; slot++)
        {
            if (previous[slot] == appearance[slot] && !(forceFirstSlot && slot == 0)) continue;
            var changed = new EquipmentAppearanceChanged((ushort)player.AutoId, slot, appearance[slot]);
            deliveries.Add(new(player, changed));
            foreach (int observer in nearby.Keys)
                deliveries.Add(new(scene[observer], changed));
        }
    }
}
