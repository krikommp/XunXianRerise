namespace Server;

public sealed partial class SavedScene
{
    public RecoveryReceipt Recover(SceneMember member, ulong revision, ulong operation, ushort actor,
        int previous, int second, RecoveryRules rules, bool fighting=false, bool guarding=false,
        bool idle=false, int hpBonus=0, int manaBonus=0)
    {
        Check(member);
        var edit = new RecoveryEdit(actor,previous,second,rules,fighting,guarding,idle,hpBonus,manaBonus);
        var result = world.EditSave(member.Id,member.Generation,revision,operation,edit.Command,recovery:edit);
        return new(result,result.StartsWith("OK ",StringComparison.Ordinal) ? edit.Messages : []);
    }
}
