using Server;

namespace XunXian.Protocol;

public abstract record ServerMessage;

public sealed record PlayerAttribute(ushort Index, int Value) : ServerMessage;
public sealed record LegacyPlayerAttribute(int Index, int Value) : ServerMessage;
public sealed record ActorRatio(ushort Actor, byte AttributeFlag, ushort Percentage) : ServerMessage;
public sealed record InventoryAdd(InventoryUnit Unit) : ServerMessage;
public sealed record InventoryRemove(ushort Position) : ServerMessage;
public sealed record InventoryQuantity(ushort Position, ushort Quantity) : ServerMessage;
public sealed record InventoryRelocate(ushort Source, ushort Destination) : ServerMessage;
public sealed record InventoryReceived(ushort Template, ushort Count, byte Reason) : ServerMessage;
public sealed record InventoryConsumed(ushort Template, ushort Count, byte Reason) : ServerMessage;
public sealed record InventoryBound(ushort Position) : ServerMessage;
public sealed record InventoryUnlock(ushort Position, byte Code = 0xFF) : ServerMessage;
public sealed record LootSlot(ushort Corpse, byte Slot, uint Quantity, ushort Template) : ServerMessage;
public sealed record LootReceived(int Template, int Count) : ServerMessage;
public sealed record SkillCooldown(bool Active, ushort Group, uint Duration = 1, uint Remaining = 1) : ServerMessage;
