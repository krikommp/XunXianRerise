using System.Buffers.Binary;
using Server;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Session;
using XunXian.Gateway.Sight;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;

namespace XunXian.Gateway.Handlers;

public sealed class InventoryQuestHandler
{
    private readonly SavedScene? scene;
    private readonly OfflineControlPlane? controlPlane;
    private readonly Func<int, int, IReadOnlyList<string>?>? tableRowLookup;
    private readonly ItemUseRuntime? itemUseRuntime;
    private ulong nextQuestUnitOnlyId = 1;

    public InventoryQuestHandler(
        SavedScene? scene,
        OfflineControlPlane? controlPlane = null,
        Func<int, int, IReadOnlyList<string>?>? tableRowLookup = null,
        ItemUseRuntime? itemUseRuntime = null)
    {
        this.scene = scene;
        this.controlPlane = controlPlane;
        this.tableRowLookup = tableRowLookup;
        this.itemUseRuntime = itemUseRuntime;
    }

    public IReadOnlyList<OutboundDelivery> HandleNativeCommand(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        if (body.Length != 9 || body[0] != 0x29) return [];

        return body[1] switch
        {
            0x0A => HandleMoveOrEquip(session, body, allPeers, sightRadius),
            0x2C => HandleAvatarToggle(session, body, allPeers, sightRadius),
            0x0B => HandleItemUse(session, body),
            0x02 => HandleQuestAccept(session, body),
            0x06 => HandleQuestComplete(session, body),
            _ => []
        };
    }

    private IReadOnlyList<OutboundDelivery> HandleMoveOrEquip(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        ushort source = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2));
        ushort destination = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(4, 2));
        var save = ReadSave(session);
        if (save == null) return [];

        bool isEquip = source >= 1800 || destination < 200 || destination >= 1800;
        if (isEquip && tableRowLookup != null)
        {
            var prevEq = session.VisibleEquipment.ToArray();
            var eqMove = EquipmentRuntime.MoveSavedEquipment(tableRowLookup, save, source, destination);
            if (eqMove == null) return [];

            WriteSave(session, eqMove.Blob);
            session.VisibleEquipment = EquipmentAppearance.PlayerEquipmentAppearance(
                tableRowLookup, eqMove.Blob, session.Appearance.Model & 0xffff);

            ushort actualDest = eqMove.Packets.Length > 0 && eqMove.Packets[0].Length >= 7
                ? BinaryPrimitives.ReadUInt16LittleEndian(eqMove.Packets[0].AsSpan(5, 2))
                : destination;

            var deliveries = new List<OutboundDelivery>
            {
                new(session, 0, GatewayWorldEntry.EncodeItemMove(source, actualDest))
            };
            BroadcastEquipmentChanges(session, prevEq, session.VisibleEquipment, allPeers, sightRadius, deliveries);
            return deliveries;
        }

        int StackLimit(ushort templateId)
        {
            if (tableRowLookup == null) return 1;
            var row = tableRowLookup(TableIds.Item, templateId);
            if (row == null || row.Count <= 34) return 1;
            return int.TryParse(row[34].Trim(), out int limit) && limit > 0 ? limit : 1;
        }

        var bagMove = SavedInventory.Move(save, source, destination, 0, StackLimit);
        if (bagMove == null) return [];

        WriteSave(session, bagMove.Blob);
        return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeItemMove(source, destination))];
    }

    private IReadOnlyList<OutboundDelivery> HandleAvatarToggle(
        GatewayPeerSession session,
        ReadOnlySpan<byte> body,
        IReadOnlyCollection<GatewayPeerSession> allPeers,
        double sightRadius)
    {
        ushort flagIndex = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(4, 2));
        var save = ReadSave(session);
        if (save == null) return [];

        var unlocked = SavedPlayerState.UnlockedFlags(SaveDocument.Parse(save));
        bool newState = !unlocked.Contains(flagIndex);
        var updated = SavedPlayerState.UpdateBitFlags(save, new Dictionary<int, bool> { [flagIndex] = newState });
        WriteSave(session, updated);

        var prevEq = session.VisibleEquipment.ToArray();
        if (tableRowLookup != null)
        {
            session.VisibleEquipment = EquipmentAppearance.PlayerEquipmentAppearance(
                tableRowLookup, updated, session.Appearance.Model & 0xffff);
        }

        var deliveries = new List<OutboundDelivery>
        {
            new(session, 0, GatewayWorldEntry.EncodePlayerBitFlag(flagIndex, newState))
        };
        if (tableRowLookup != null)
        {
            BroadcastEquipmentChanges(session, prevEq, session.VisibleEquipment, allPeers, sightRadius, deliveries, forceSlot0: true);
        }
        return deliveries;
    }

    private IReadOnlyList<OutboundDelivery> HandleItemUse(GatewayPeerSession session, ReadOnlySpan<byte> body)
    {
        ushort position = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2));
        var save = ReadSave(session);
        if (save == null) return [];

        if (itemUseRuntime != null)
        {
            var pending = itemUseRuntime.Begin(save, position, session.SceneId);
            if (pending == null)
            {
                return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeItemUnlock(position))];
            }
            var finish = itemUseRuntime.Finish(save, pending, (int)session.CharacterId, session.SceneId, DateTimeOffset.UtcNow.ToUnixTimeSeconds());
            if (finish == null)
            {
                return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeItemUnlock(position))];
            }
            WriteSave(session, finish.SaveBlob);
            var deliveries = new List<OutboundDelivery>
            {
                new(session, 0, GatewayWorldEntry.EncodeItemUnlock(position))
            };
            foreach (var pkt in finish.Packets)
            {
                deliveries.Add(new OutboundDelivery(session, 0, pkt));
            }
            return deliveries;
        }

        var (units, _) = SavedInventory.Read(save);
        var unit = units.Values.FirstOrDefault(u => u.Position == position);
        if (unit == null) return [new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeItemUnlock(position))];

        byte[] updated;
        var outDeliveries = new List<OutboundDelivery>();
        if (unit.Quantity > 1)
        {
            updated = SavedInventory.Update(save, [unit.WithQuantity((ushort)(unit.Quantity - 1))]);
        }
        else
        {
            updated = SavedInventory.Update(save, [], removed: [unit.Id]);
            outDeliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeItemRemove(position)));
        }
        WriteSave(session, updated);
        outDeliveries.Add(new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeItemConsumeNotice(unit.Template, 1, 7)));
        return outDeliveries;
    }

    private IReadOnlyList<OutboundDelivery> HandleQuestAccept(GatewayPeerSession session, ReadOnlySpan<byte> body)
    {
        ushort questId = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2));
        var save = ReadSave(session);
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
            WriteSave(session, updated);
        }
        else if (scene != null && session.SceneMember != null)
        {
            scene.SetQuestStatus(session.SceneMember, scene.Revision(session.SceneMember), session.NextOperationId++, questId, 2);
        }

        return
        [
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeQuestAdded(questId, 0)),
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeQuestStatus(questId, 2)),
        ];
    }

    private IReadOnlyList<OutboundDelivery> HandleQuestComplete(GatewayPeerSession session, ReadOnlySpan<byte> body)
    {
        ushort questId = BinaryPrimitives.ReadUInt16LittleEndian(body.Slice(2, 2));
        var save = ReadSave(session);
        if (save != null)
        {
            var updated = SavedQuests.UpdateStatus(save, questId, 1);
            if (SavedQuests.ReadUnits(updated).ContainsKey(questId))
            {
                updated = SavedQuests.RemoveUnit(updated, questId);
            }
            WriteSave(session, updated);
        }
        else if (scene != null && session.SceneMember != null)
        {
            scene.SetQuestStatus(session.SceneMember, scene.Revision(session.SceneMember), session.NextOperationId++, questId, 1);
        }

        return
        [
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeQuestAdded(questId, 0xFF)),
            new OutboundDelivery(session, 0, GatewayWorldEntry.EncodeQuestStatus(questId, 1)),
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
            .Where(p => p.InWorld && p.SceneId == session.SceneId && p.HandshakeState == PeerHandshakeState.Established)
            .ToArray();
        var snapshots = peersInScene.Select(p => new SightSnapshotPeer(p.CharacterId, p.AutoId, p.Position)).ToArray();
        var observer = new SightSnapshotPeer(session.CharacterId, session.AutoId, session.Position);
        var query = GatewaySight.Nearby(snapshots, [], sightRadius, observer).First();
        var byAutoId = peersInScene.ToDictionary(p => p.AutoId);

        for (byte slot = 0; slot < 8; slot++)
        {
            if (prevEq[slot] == nextEq[slot] && !(forceSlot0 && slot == 0)) continue;
            var pkt = GatewayWorldEntry.EncodeEquipmentAppearance((ushort)session.AutoId, slot, nextEq[slot]);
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

    private byte[]? ReadSave(GatewayPeerSession session)
    {
        var fromPlane = controlPlane?.ReadSave(session.CharacterId.ToString());
        if (fromPlane != null) return fromPlane;
        var activeScene = session.ActiveScene ?? scene;
        if (activeScene != null && session.SceneMember != null)
            return activeScene.Snapshot(session.SceneMember);
        return null;
    }

    private void WriteSave(GatewayPeerSession session, byte[] updated)
    {
        if (controlPlane != null)
        {
            controlPlane.WriteSave(session.CharacterId.ToString(), updated);
            session.HasCombatSaveUpdates = true;
        }
    }
}
