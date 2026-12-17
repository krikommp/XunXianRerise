using Server;

namespace XunXian.Protocol;

public sealed record InventoryAdd(InventoryUnit Unit) : ServerMessage;
public sealed record InventoryRemove(ushort Position) : ServerMessage;
public sealed record InventoryQuantity(ushort Position, ushort Quantity) : ServerMessage;
public sealed record InventoryRelocate(ushort Source, ushort Destination) : ServerMessage;
public sealed record InventoryReceived(ushort Template, ushort Count, byte Reason) : ServerMessage;
public sealed record InventoryConsumed(ushort Template, ushort Count, byte Reason) : ServerMessage;
public sealed record InventoryBound(ushort Position) : ServerMessage;
public sealed record InventoryUnlock(ushort Position, byte Code = 0xFF) : ServerMessage;
public sealed record InventoryUseAnimation(ushort Animation, ushort Steps) : ServerMessage;
public sealed record EquipmentAppearanceChanged(ushort ObjectAutoId, byte Slot, ushort Model) : ServerMessage;
public sealed record LootDialog(ushort CorpseAutoId) : ServerMessage;
public sealed record LootSlot(ushort Corpse, byte Slot, uint Quantity, ushort Template) : ServerMessage;
public sealed record LootReceived(int Template, int Count) : ServerMessage;
