namespace Server;

public sealed partial class SavedScene
{
    public string GrantSkill(SceneMember member, ulong revision, ulong operation, int skill, int rank = 1)
    {
        Check(member);
        return world.EditSave(member.Id, member.Generation, revision, operation, $"skill {skill} {rank}");
    }

    internal static byte[] ApplySkill(byte[] blob, int skill, int rank) =>
        SavedSkills.GrantPlayerSkills(blob, [skill], new Dictionary<int,int> { [skill] = rank }).Blob;
}
