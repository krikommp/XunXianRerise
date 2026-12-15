namespace Server;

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
