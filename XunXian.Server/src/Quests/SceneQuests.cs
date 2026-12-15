namespace Server;

public sealed partial class SavedScene
{
    public string AddQuestUnit(SceneMember member, ulong revision, ulong operation, int quest, ulong onlyId, int timeout)
    {
        Check(member);
        return world.EditSave(member.Id, member.Generation, revision, operation, $"quest-add {quest} {onlyId} {timeout}");
    }

    public string SetQuestProgress(SceneMember member, ulong revision, ulong operation, int quest, int slot, int value)
    {
        Check(member);
        return world.EditSave(member.Id, member.Generation, revision, operation, $"quest-progress {quest} {slot} {value}");
    }

    public string RemoveQuestUnit(SceneMember member, ulong revision, ulong operation, int quest)
    {
        Check(member);
        return world.EditSave(member.Id, member.Generation, revision, operation, $"quest-remove {quest}");
    }

    internal static byte[] ApplyQuestProgress(byte[] blob, int id, int slot, int value)
    {
        try { return SavedQuests.UpdateProgress(blob, id, slot, value); }
        catch (KeyNotFoundException ex) { throw new InvalidDataException("QUEST_NOT_ACTIVE", ex); }
    }
}
