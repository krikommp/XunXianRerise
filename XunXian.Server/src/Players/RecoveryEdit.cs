using System.Globalization;

namespace Server;

public sealed record RecoveryReceipt(string Result, byte[][] Packets);

internal sealed class RecoveryEdit(ushort actor, int previous, int second, RecoveryRules rules,
    bool fighting, bool guarding, bool idle, int hpBonus, int manaBonus)
{
    internal int? AvailablePackets { get; init; }
    internal FormattableString Command => $"recover {actor} {previous} {second} {(fighting?1:0)} {(guarding?1:0)} {(idle?1:0)} {hpBonus} {manaBonus}";
    internal byte[][] Packets { get; private set; } = [];

    internal string Resolve(byte[] save)
    {
        try
        {
            var result = NaturalRecovery.Apply(save,actor,previous,second,rules,fighting,guarding,idle,hpBonus,manaBonus);
            if (AvailablePackets is int available)
            {
                if (result.Packets.Length > available) throw new InvalidDataException("recovery_capacity");
                if (result.Packets.Length == 0) return string.Empty;
            }
            Packets = result.Packets;
            return string.Concat(result.Changes.Select(p=>FormattableString.Invariant($" {p.Key} {p.Value}")));
        }
        catch (Exception e) when (e is ArgumentException or KeyNotFoundException or OverflowException or FormatException or IndexOutOfRangeException)
        {
            throw new InvalidDataException("invalid recovery input",e);
        }
    }

    internal static byte[] Replay(byte[] current,string[] delta)
    {
        if (delta.Length > 8 || delta.Length % 2 != 0) throw new InvalidDataException("invalid recovery delta");
        Dictionary<int,int> changes = [];
        for (int i=0;i<delta.Length;i+=2)
        {
            int index = int.Parse(delta[i],CultureInfo.InvariantCulture);
            if (index is not (7 or 8 or 10 or 25) || !changes.TryAdd(index,int.Parse(delta[i+1],CultureInfo.InvariantCulture)))
                throw new InvalidDataException("invalid recovery attribute");
        }
        return changes.Count == 0 ? current : SavedPlayerState.UpdateAttributes(current,changes);
    }
}

public sealed partial class SavedScene
{
    public RecoveryReceipt Recover(SceneMember member, ulong revision, ulong operation, ushort actor,
        int previous, int second, RecoveryRules rules, bool fighting=false, bool guarding=false,
        bool idle=false, int hpBonus=0, int manaBonus=0)
    {
        Check(member);
        var edit = new RecoveryEdit(actor,previous,second,rules,fighting,guarding,idle,hpBonus,manaBonus);
        var result = world.EditSave(member.Id,member.Generation,revision,operation,edit.Command,recovery:edit);
        return new(result,result.StartsWith("OK ",StringComparison.Ordinal) ? edit.Packets : []);
    }
}
