namespace Server;

public sealed partial class SavedScene
{
    public ushort[] VisibleEquipment(SceneMember observer, SceneMember subject,
        Func<int,int,IReadOnlyList<string>?> row)
    {
        Check(observer);
        Check(subject);
        if (!Nearby(observer).Contains(subject.Id)) throw new InvalidOperationException("world:NotVisible");
        var save = Snapshot(subject);
        if (!SaveDocument.Parse(save).Cells(10).TryGetValue(0, out int model))
            throw new InvalidOperationException("world:MissingModel");
        return EquipmentAppearance.PlayerEquipmentAppearance(row,save,model & 0xffff);
    }
}
