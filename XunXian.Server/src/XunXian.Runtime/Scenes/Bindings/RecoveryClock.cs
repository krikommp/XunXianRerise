namespace Server;

public sealed record RecoveryActivity(bool Fighting = false, bool Guarding = false, bool Moving = false,
    bool PendingCast = false, bool SocialAction = false, bool AwaitingRevival = false,
    int HealthBonus = 0, int ManaBonus = 0);

public sealed partial class SavedScene
{
    // The caller supplies the same monotonically increasing logic frame for all online members.
    public RecoveryReceipt PollRecovery(SceneMember member, ulong operation, ushort actor, long frame,
        int availablePackets, RecoveryRules rules, RecoveryActivity activity)
    {
        Check(member);
        ArgumentOutOfRangeException.ThrowIfNegative(frame);
        ArgumentOutOfRangeException.ThrowIfNegative(availablePackets);
        long second = checked(frame + actor) / (1000 / WorldClock.StepMs);
        if (member.RecoverySecond is not long previous || activity.AwaitingRevival)
        {
            member.RecoverySecond = second;
            return new("OK primed", []);
        }
        if (second <= previous) return new("OK waiting", []);
        var edit = new RecoveryEdit(actor, checked((int)previous), checked((int)second), rules,
            activity.Fighting, activity.Guarding, !(activity.Moving || activity.PendingCast || activity.SocialAction),
            activity.HealthBonus, activity.ManaBonus) { AvailablePackets = availablePackets };
        string result = world.EditSave(member.Id,member.Generation,Revision(member),operation,edit.Command,recovery:edit);
        if (!result.StartsWith("OK ",StringComparison.Ordinal)) return new(result, []);
        member.RecoverySecond = second;
        return new(result,edit.Messages);
    }
}
