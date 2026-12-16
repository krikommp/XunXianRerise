using XunXian.Protocol;

namespace Server;

public sealed record RecoveryRules(IReadOnlySet<int> Levels, Func<int,int,IReadOnlyList<string>?> Row,
    Func<int,int,int>? PrimaryStat = null);
public sealed record RecoveryNotice(ServerMessage Message, bool OwnerOnly);
public sealed record RecoveryResult(byte[] Save, RecoveryNotice[] Notices, IReadOnlyDictionary<int,int> Changes)
{
    public ServerMessage[] Messages { get; } = Notices.Select(n => n.Message).ToArray();
}

public static class NaturalRecovery
{
    public static RecoveryResult Apply(byte[] save, ushort actor, int previous, int second, RecoveryRules rules,
        bool fighting=false, bool guarding=false, bool idle=false, int hpBonus=0, int manaBonus=0)
    {
        if (previous < 0 || second < previous) throw new ArgumentOutOfRangeException(nameof(second));
        var a = SaveDocument.Parse(save).Cells(10);
        Dictionary<int,int> changes = [];
        List<RecoveryNotice> messages = [];
        if (a.GetValueOrDefault(7) <= 0 || !a.TryGetValue(1,out int level) || !rules.Levels.Contains(level))
            return new(save,[],changes);
        void Restore(int index, long cap, long amount, byte flag=0)
        {
            int current = a.GetValueOrDefault(index);
            if (amount <= 0 || current >= cap) return;
            int value = checked((int)Math.Min(cap,current+amount));
            changes.Add(index,value);
            messages.Add(new(new PlayerAttribute(checked((ushort)index),value), OwnerOnly: true));
            if (flag != 0) messages.Add(new(new ActorRatio(actor,flag,checked((ushort)(value*100L/cap))), OwnerOnly: false));
        }
        int periods = second/3-previous/3, ticks = second/5-previous/5;
        bool passive = periods > 0 && !fighting;
        var gear = passive || ticks > 0 ? EquipmentRuntime.FlatEquipmentAttributes(rules.Row,save) : null;
        int Primary(int index,int value) => rules.PrimaryStat?.Invoke(index,value) ?? value;
        static long Floor(int value,int divisor) => (long)Math.Floor((double)value/divisor);
        checked
        {
            if (passive)
            {
                int body = a[4]+gear![1], spirit = Primary(2,a[5]+gear[2]);
                Restore(7,10L*body+a.GetValueOrDefault(12)+hpBonus,(12+Floor(Primary(1,body),12))*periods,8);
                if (a.GetValueOrDefault(33)!=2 && a[42]!=10)
                    Restore(8,10L*spirit+a.GetValueOrDefault(13),(10+Floor(spirit,5)+manaBonus)*periods,9);
            }
            if (a.GetValueOrDefault(26)!=0) Restore(25,a[26],10L*(second-previous),42);
            if (ticks > 0)
            {
                int column = guarding ? 3 : !fighting ? 4 : idle ? 6 : 5;
                var text = rules.Row(33,level)?.ElementAtOrDefault(column);
                int divisor = KeyIndex.Decimal(text ?? "") ?? throw new InvalidDataException("missing stamina divisor");
                if (divisor > 0)
                {
                    int cap = (Primary(3,a[6]+gear![3]) >> 1)+a.GetValueOrDefault(15);
                    Restore(10,cap,Floor(cap,divisor)*ticks);
                }
            }
        }
        return new(changes.Count==0 ? save : SavedPlayerState.UpdateAttributes(save,changes),messages.ToArray(),changes);
    }
}
