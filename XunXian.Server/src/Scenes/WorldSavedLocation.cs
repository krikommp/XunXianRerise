namespace Server;

public sealed partial class World
{
    internal ulong EnterSaved(ulong id, ulong account, float[] initial)
    {
        Require(!journal.Faulted, "world_io");
        if (!actors.ContainsKey(id))
        {
            string create = FormattableString.Invariant($"create-positioned {id} {account} {Xyz(initial)}");
            var result = Execute(create);
            if (result != "OK") throw Error(result);
        }
        var actor = Owned(id, account);
        Require(!actor.Online, "world:AlreadyOnline");
        var entered = Execute(FormattableString.Invariant($"enter {id} {account} {actor.Generation}"));
        if (!entered.StartsWith("OK ", StringComparison.Ordinal)) throw Error(entered);
        return actor.Generation;
    }

    internal byte[] ProjectSavedLocation(ulong id, ulong generation, byte[] seed, SceneTemplate template)
    {
        var actor = Member(id, generation);
        seed = editedSaves.GetValueOrDefault(id, seed);
        var save = SaveDocument.Parse(seed);
        Require(save.Scalar(4) is ulong character && character == id &&
            save.Scalar(5) is ulong account && actor.Account == account, "world:WrongAccount");
        return SavedLocation.RelocatePlayerSave(seed, template.SceneId, template.Host,
            actor.Exact ?? throw Error("world:MissingPosition3"));
    }

    internal ulong SavedRevision(ulong id, ulong generation) => Member(id, generation).Revision;

    internal ulong[] NearbyIds(ulong id, ulong generation) =>
        Visible(Member(id, generation), true).Select(a => a.Id).ToArray();
}
