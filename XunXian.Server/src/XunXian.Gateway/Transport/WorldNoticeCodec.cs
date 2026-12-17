using XunXian.Protocol;
using static System.Buffers.Binary.BinaryPrimitives;

namespace XunXian.Gateway.Transport;

public static class WorldNoticeCodec
{
    public static byte[] Encode(ServerMessage message) => message switch
    {
        PlayerAttribute attribute => EncodeAttribute(attribute),
        LegacyPlayerAttribute attribute => EncodeLegacyAttribute(attribute),
        ActorRatio ratio => EncodeRatio(ratio),
        InventoryAdd(var unit) => [0x71, 0xCC, 0, .. unit.AddHeader, .. unit.AddFields, .. unit.AddData],
        InventoryRemove(var position) => InventoryWord(1, position),
        InventoryQuantity(var position, var quantity) => InventoryWords(2, position, quantity),
        InventoryRelocate(var source, var destination) => InventoryWords(3, source, destination),
        InventoryReceived(var template, var count, var reason) => [.. InventoryWords(4, template, count), reason],
        InventoryConsumed(var template, var count, var reason) => [.. InventoryWords(5, template, count), reason],
        InventoryBound(var position) => [.. InventoryWord(6, position), 5, 1, 0, 0, 0],
        InventoryUnlock(var position, var code) => [.. InventoryWord(11, position), code],
        InventoryUseAnimation(var animation, var steps) =>
            [0x71, 0xCB, 3, (byte)animation, (byte)(animation >> 8), (byte)steps, (byte)(steps >> 8)],
        SkillCooldown cooldown => EncodeCooldown(cooldown),
        LootSlot slot => EncodeLootSlot(slot),
        LootReceived loot => EncodeLootReceived(loot),
        _ => throw new ArgumentOutOfRangeException(nameof(message), message.GetType().Name)
    };

    private static byte[] EncodeAttribute(PlayerAttribute message)
    {
        byte[] data = [0x71, 0xB6, 0, 0, 0, 0, 0, 0];
        WriteUInt16LittleEndian(data.AsSpan(2), message.Index);
        WriteInt32LittleEndian(data.AsSpan(4), message.Value);
        return data;
    }

    private static byte[] EncodeLegacyAttribute(LegacyPlayerAttribute message)
    {
        byte[] data = [0x71, 0x09, 0, 0, 0, 0, 0, 0, 0, 0];
        WriteInt32LittleEndian(data.AsSpan(2), message.Index);
        WriteInt32LittleEndian(data.AsSpan(6), message.Value);
        return data;
    }

    private static byte[] EncodeRatio(ActorRatio message)
    {
        var data = new byte[19];
        data[0] = 0x71;
        data[1] = 0x85;
        WriteUInt16LittleEndian(data.AsSpan(2), message.Actor);
        data[4] = message.AttributeFlag;
        WriteUInt16LittleEndian(data.AsSpan(5), message.Percentage);
        return data;
    }

    private static byte[] InventoryWord(byte operation, ushort first) =>
        [0x71, 0xCC, operation, (byte)first, (byte)(first >> 8)];

    private static byte[] InventoryWords(byte operation, ushort first, ushort second) =>
        [.. InventoryWord(operation, first), (byte)second, (byte)(second >> 8)];

    private static byte[] EncodeCooldown(SkillCooldown message)
    {
        var data = new byte[13];
        data[0] = 0x71;
        data[1] = 0xBF;
        data[2] = message.Active ? (byte)1 : (byte)0;
        WriteUInt16LittleEndian(data.AsSpan(3), message.Group);
        WriteUInt32LittleEndian(data.AsSpan(5), message.Active ? message.Duration : 0);
        WriteUInt32LittleEndian(data.AsSpan(9), message.Active ? message.Remaining : 0);
        return data;
    }

    private static byte[] EncodeLootSlot(LootSlot message)
    {
        byte[] data = [0x71, 0x8D, 0, 0, message.Slot, 0, 0, 0, 0, 0];
        WriteUInt16LittleEndian(data.AsSpan(2), message.Corpse);
        data[5] = (byte)message.Quantity;
        data[6] = (byte)(message.Quantity >> 8);
        data[7] = (byte)(message.Quantity >> 16);
        WriteUInt16LittleEndian(data.AsSpan(8), message.Template);
        return data;
    }

    private static byte[] EncodeLootReceived(LootReceived message)
    {
        // Talk 1013 with four arguments. Its recipient is the GBK string 您.
        byte[] data = [0x71, 0xFF, 6, 4, 1, 0, 0, 0, 0, 3, 2, 0xC4, 0xFA, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0];
        WriteInt32LittleEndian(data.AsSpan(5), 1013);
        WriteInt32LittleEndian(data.AsSpan(14), message.Template);
        WriteInt32LittleEndian(data.AsSpan(19), message.Count);
        return data;
    }
}
