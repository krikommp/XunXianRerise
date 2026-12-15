namespace Server;

internal static class SceneGameplay
{
    internal static string Dispatch(SavedScene scene, SceneRules rules, SceneMember member, string[] words)
    {
        if (words.Length < 6) return "ERR malformed";
        var revision = ulong.Parse(words[3]);
        var operation = ulong.Parse(words[4]);
        return words switch
        {
            ["equip",_,_,_,_,var from,var to] => scene.Equip(member,revision,operation,ushort.Parse(from),ushort.Parse(to),rules.Row),
            ["item",_,_,_,_,var from,var to,var count] => scene.MoveRegisteredItem(member,revision,operation,
                ushort.Parse(from),ushort.Parse(to),ushort.Parse(count),rules.StackLimit),
            ["quest-add",_,_,_,_,var id,var uid,var timeout] => scene.AddQuestUnit(member,revision,operation,int.Parse(id),ulong.Parse(uid),int.Parse(timeout)),
            ["quest-progress",_,_,_,_,var id,var slot,var value] => scene.SetQuestProgress(member,revision,operation,int.Parse(id),int.Parse(slot),int.Parse(value)),
            ["quest",_,_,_,_,var id,var status] => scene.SetQuestStatus(member,revision,operation,int.Parse(id),int.Parse(status)),
            ["quest-remove",_,_,_,_,var id] => scene.RemoveQuestUnit(member,revision,operation,int.Parse(id)),
            ["skill",_,_,_,_,var skill,var rank] => scene.GrantSkill(member,revision,operation,int.Parse(skill),int.Parse(rank)),
            _ => "ERR malformed"
        };
    }
}

public sealed partial class SavedScene
{
    internal string MoveRegisteredItem(SceneMember member, ulong revision, ulong operation, ushort source,
        ushort destination, ushort quantity, Func<ushort,int> stackLimit)
    {
        Check(member);
        return world.EditSave(member.Id,member.Generation,revision,operation,
            $"bag-move {source} {destination} {quantity}", stackLimit:stackLimit);
    }
}
