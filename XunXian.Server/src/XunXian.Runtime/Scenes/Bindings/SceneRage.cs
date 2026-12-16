using XunXian.Protocol;

namespace Server;

public sealed record RageReceipt(string Result, PlayerAttribute? Attribute, ActorRatio? Ratio, ulong[] Viewers);

public sealed partial class SavedScene
{
    public RageReceipt ChangeRage(SceneMember member, ulong revision, ulong operation, ushort actor, int delta,
        int availablePackets, Func<ulong,bool> canReceive)
    {
        Check(member);
        RageChange? change = null;
        ulong[] viewers = [];
        RageChange? Prepare(byte[] save)
        {
            change = RageChange.Apply(save,actor,delta,availablePackets);
            if (change?.Broadcast != null)
                viewers = Nearby(member).Where(id => id == member.Id || canReceive(id)).ToArray();
            return change;
        }
        var result = world.EditSave(member.Id,member.Generation,revision,operation,$"rage {actor} {delta}",rage:Prepare);
        if (!result.StartsWith("OK ",StringComparison.Ordinal) || change?.Attribute == null)
            return new(result,null,null,[]);
        return new(result,change.Attribute,change.Broadcast,viewers);
    }
}
