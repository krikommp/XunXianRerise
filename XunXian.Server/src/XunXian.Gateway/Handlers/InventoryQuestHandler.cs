using XunXian.Persistence;
using XunXian.Protocol;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;

namespace XunXian.Gateway.Handlers;

public sealed class InventoryQuestHandler
{
    private readonly OfflineControlPlane controlPlane;
    private readonly Func<int, int, IReadOnlyList<string>?>? tableRowLookup;
    private readonly ItemUseRuntime? itemUseRuntime;
    private ulong nextQuestUnitOnlyId = 1;

    public InventoryQuestHandler(
        OfflineControlPlane controlPlane,
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null,
        ItemUseRuntime? itemUseRuntime = null)
    {
        this.controlPlane = controlPlane;
        this.tableRowLookup = tableRowLookup;
        this.itemUseRuntime = itemUseRuntime;
    }

    internal IReadOnlyList<OutboundDelivery> HandleMoveOrEquip(
        GatewayPeerSession session,
        ushort source, ushort destination,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        var snapshot = ReadSave(session);
        var save = snapshot?.Save;
        if (save == null) return [];

        bool isEquip = source >= 1800 || destination < 200 || destination >= 1800;
        if (tableRowLookup == null) return [];
        if (isEquip)
        {
            var prevEq = session.Player.VisibleEquipment.ToArray();
            var eqMove = EquipmentRuntime.MoveSavedEquipment(tableRowLookup, save, source, destination);
            if (eqMove == null) return [];

            controlPlane.UpdateCharacter(snapshot!, eqMove.Blob);
            session.Player.VisibleEquipment = EquipmentAppearance.PlayerEquipmentAppearance(
                tableRowLookup, eqMove.Blob, session.Player.Appearance.Model & 0xffff);

            var deliveries = new List<OutboundDelivery>
            {
                new(session, 0, new InventoryRelocate(source, eqMove.Destination))
            };
            BroadcastEquipmentChanges(session, prevEq, session.Player.VisibleEquipment, allPeers, sightRadius, deliveries);
            return deliveries;
        }

        int StackLimit(ushort templateId)
        {
            var row = tableRowLookup(TableIds.Item, templateId);
            return InventoryRuntime.StackLimit(row);
        }

        var bagMove = SavedInventory.Move(save, source, destination, 0, StackLimit);
        if (bagMove == null) return [];

        controlPlane.UpdateCharacter(snapshot!, bagMove.Blob);
        return [new OutboundDelivery(session, 0, new InventoryRelocate(source, destination))];
    }

    internal IReadOnlyList<OutboundDelivery> HandleAvatarToggle(
        GatewayPeerSession session,
        ushort flagIndex,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        var snapshot = ReadSave(session);
        var save = snapshot?.Save;
        if (save == null) return [];

        var unlocked = SavedPlayerState.UnlockedFlags(SaveDocument.Parse(save));
        bool newState = !unlocked.Contains(flagIndex);
        var updated = SavedPlayerState.UpdateBitFlags(save, new Dictionary<int, bool> { [flagIndex] = newState });
        controlPlane.UpdateCharacter(snapshot!, updated);

        var prevEq = session.Player.VisibleEquipment.ToArray();
        if (tableRowLookup != null)
        {
            session.Player.VisibleEquipment = EquipmentAppearance.PlayerEquipmentAppearance(
                tableRowLookup, updated, session.Player.Appearance.Model & 0xffff);
        }

        var deliveries = new List<OutboundDelivery>
        {
            new(session, 0, new PlayerBitFlag(flagIndex, newState))
        };
        if (tableRowLookup != null)
        {
            BroadcastEquipmentChanges(session, prevEq, session.Player.VisibleEquipment, allPeers, sightRadius, deliveries, forceSlot0: true);
        }
        return deliveries;
    }

    internal IReadOnlyList<OutboundDelivery> HandleItemUse(GatewayPeerSession session, ushort position)
    {
        var snapshot = ReadSave(session);
        var save = snapshot?.Save;
        if (save == null) return [];

        if (itemUseRuntime != null)
        {
            var pending = itemUseRuntime.Begin(save, position, session.SceneId);
            if (pending == null)
            {
                return [new OutboundDelivery(session, 0, new InventoryUnlock(position))];
            }
            var finish = itemUseRuntime.Finish(save, pending, (int)session.CharacterId, session.SceneId, DateTimeOffset.UtcNow.ToUnixTimeSeconds());
            if (finish == null)
            {
                return [new OutboundDelivery(session, 0, new InventoryUnlock(position))];
            }
            controlPlane.UpdateCharacter(snapshot!, finish.SaveBlob);
            var deliveries = new List<OutboundDelivery>
            {
                new(session, 0, new InventoryUnlock(position))
            };
            foreach (var message in finish.Messages)
            {
                deliveries.Add(new OutboundDelivery(session, 0, message));
            }
            return deliveries;
        }

        // The client locks the slot until the server replies. Preserve the item if no use rules are mounted.
        return [new OutboundDelivery(session, 0, new InventoryUnlock(position))];
    }

    internal IReadOnlyList<OutboundDelivery> HandleQuestAccept(GatewayPeerSession session, ushort questId)
    {
        var snapshot = ReadSave(session);
        var save = snapshot?.Save;
        if (save != null)
        {
            var updated = SavedQuests.UpdateStatus(save, questId, 2);
            var existingUnits = SavedQuests.ReadUnits(updated);
            if (!existingUnits.ContainsKey(questId))
            {
                ulong onlyId = Interlocked.Increment(ref nextQuestUnitOnlyId);
                while (existingUnits.Values.Any(u => u.OnlyId == onlyId))
                {
                    onlyId = Interlocked.Increment(ref nextQuestUnitOnlyId);
                }
                updated = SavedQuests.AppendUnit(updated, questId, onlyId, 0);
            }
            controlPlane.UpdateCharacter(snapshot!, updated);
        }
        else return [];

        return
        [
            new OutboundDelivery(session, 0, new QuestEntry(questId)),
            new OutboundDelivery(session, 0, new QuestStatus(questId, 2)),
        ];
    }

    internal IReadOnlyList<OutboundDelivery> HandleQuestComplete(GatewayPeerSession session, ushort questId)
    {
        var snapshot = ReadSave(session);
        var save = snapshot?.Save;
        if (save != null)
        {
            var updated = SavedQuests.UpdateStatus(save, questId, 1);
            if (SavedQuests.ReadUnits(updated).ContainsKey(questId))
            {
                updated = SavedQuests.RemoveUnit(updated, questId);
            }
            controlPlane.UpdateCharacter(snapshot!, updated);
        }
        else return [];

        return
        [
            new OutboundDelivery(session, 0, new QuestEntry(questId, 0xFF)),
            new OutboundDelivery(session, 0, new QuestStatus(questId, 1)),
        ];
    }

    private void BroadcastEquipmentChanges(
        GatewayPeerSession session,
        ushort[] prevEq,
        ushort[] nextEq,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius,
        List<OutboundDelivery> deliveries,
        bool forceSlot0 = false)
    {
        var peersInScene = allPeers
            .Where(p => p.InWorld && p.SharesScene(session) && p.HandshakeState == PeerHandshakeState.Established)
            .ToArray();
        var snapshots = peersInScene.Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position)).ToArray();
        var observer = new SightSnapshotPeer(session.CharacterId, session.AutoId, session.Position);
        var query = SceneSight.Nearby(snapshots, [], sightRadius, observer).First();
        var byAutoId = peersInScene.ToDictionary(p => p.AutoId);

        for (byte slot = 0; slot < 8; slot++)
        {
            if (prevEq[slot] == nextEq[slot] && !(forceSlot0 && slot == 0)) continue;
            var pkt = new EquipmentAppearanceChanged((ushort)session.AutoId, slot, nextEq[slot]);
            deliveries.Add(new OutboundDelivery(session, 0, pkt));
            foreach (int nearbyId in query.NearbyPlayers.Keys)
            {
                if (byAutoId.TryGetValue(nearbyId, out var nearby))
                {
                    deliveries.Add(new OutboundDelivery(nearby, 0, pkt));
                }
            }
        }
    }

    private CharacterSnapshot? ReadSave(GatewayPeerSession session) =>
        controlPlane.ReadCharacter(session.AccountId, session.CharacterId);
}
