using Server;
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

        var save = storage.Materialize(snapshot);
        const int equipmentStart = EquipmentRuntime.EquipBox * InventoryRuntime.PositionStride;
        bool equipment = source >= equipmentStart || destination >= equipmentStart ||
            destination < InventoryRuntime.PositionStride;
        var moved = equipment
            ? EquipmentRuntime.MoveSavedEquipment(tables, save, source, destination)
            : SavedInventory.Move(save, source, destination, 0,
                template => InventoryRuntime.StackLimit(tables(EquipmentRuntime.ItemTable, template)));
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

    // A null result means the owned save is absent. An empty result still needs the client's slot unlocked.
    public IReadOnlyList<ServerMessage>? UseInventoryItem(OnlinePlayer player, ushort position)
    {
        if (!Registered(player) || storage.ReadCharacter(player.AccountId, player.CharacterId) is not { } snapshot)
            return null;

        var save = storage.Materialize(snapshot);
        if (itemUse?.Begin(save, position, player.SceneId) is not { } pending ||
            itemUse.Finish(save, pending, (int)player.CharacterId, player.SceneId,
                DateTimeOffset.UtcNow.ToUnixTimeSeconds()) is not { } finished) return [];

        storage.UpdateCharacter(snapshot, finished.SaveBlob);
        return finished.Messages;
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
