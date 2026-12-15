namespace Server;

internal sealed class EquipmentEdit(ushort source, ushort target, Func<int,int,IReadOnlyList<string>?> row)
{
    internal string Resolve(byte[] current)
    {
        try
        {
            var moved = EquipmentRuntime.MoveSavedEquipment(row,current,source,target)
                ?? throw new InvalidDataException("world:InvalidEquipmentMove");
            // SavedInventory.Update appends one list record immediately before the terminator.
            return SaveDelta.Encode(current,moved.Blob);
        }
        catch (Exception ex) when (ex is KeyNotFoundException or IndexOutOfRangeException or ArgumentOutOfRangeException or FormatException or OverflowException)
        {
            throw new InvalidDataException("world:InvalidEquipmentInput",ex);
        }
    }

    internal static byte[] Replay(byte[] current,string encoded)
    {
        byte[] group = SaveDelta.Decode(encoded);
        if (group.Length is not (145 or 286) || group is not [0x10,74,0,0x12,..,0x11] ||
            (group.Length == 286 && group[144] != 0x12)) throw new InvalidDataException("invalid equipment delta");
        return SaveDelta.Append(current,group);
    }
}

public sealed partial class SavedScene
{
    public string Equip(SceneMember member, ulong revision, ulong operation, ushort source, ushort target,
        Func<int,int,IReadOnlyList<string>?> row)
    {
        Check(member);
        return world.EditSave(member.Id,member.Generation,revision,operation,$"equip {source} {target}",
            equipment:new EquipmentEdit(source,target,row));
    }
}
