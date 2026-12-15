namespace Server;

public sealed partial class SavedScene
{
    public string ReviveAtPortal(SceneMember member, ulong revision, ulong operation, PortalRules rules)
    {
        Check(member);
        ArgumentNullException.ThrowIfNull(rules);
        return world.EditSave(member.Id,member.Generation,revision,operation,$"relive",rules);
    }
}
