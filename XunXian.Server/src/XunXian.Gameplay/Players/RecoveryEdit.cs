using XunXian.Protocol;
using System.Globalization;

namespace Server;

public sealed record RecoveryReceipt(string Result, ServerMessage[] Messages);

internal sealed class RecoveryEdit(ushort actor, int previous, int second, RecoveryRules rules,
    bool fighting, bool guarding, bool idle, int hpBonus, int manaBonus)
{
    internal int? AvailablePackets { get; init; }
    internal FormattableString Command => $"recover {actor} {previous} {second} {(fighting?1:0)} {(guarding?1:0)} {(idle?1:0)} {hpBonus} {manaBonus}";
    internal ServerMessage[] Messages { get; private set; } = [];

    internal string Resolve(byte[] save)
    {
        try
        {
            var result = NaturalRecovery.Apply(save,actor,previous,second,rules,fighting,guarding,idle,hpBonus,manaBonus);
            if (AvailablePackets is int available)
            {
                if (result.Messages.Length > available) throw new InvalidDataException("recovery_capacity");
                if (result.Messages.Length == 0) return string.Empty;
            }
            Messages = result.Messages;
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
