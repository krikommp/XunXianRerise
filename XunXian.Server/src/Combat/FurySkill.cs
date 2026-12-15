using Row = System.Collections.Generic.IReadOnlyList<string>;

namespace Server;

public sealed record FurySkill(int CooldownGroup, int Cooldown, double CostDelay, double ReleaseDelay,
    int Group, int Immediate, int Interval, int Gain, int Duration, double Animation)
{
    public const int Id = 2035;
    public static FurySkill Load(Func<int,int,Row?> lookup)
    {
        const double step = WorldClock.StepMs / 1000.0;
        Row Read(int table,int key,int last)
        {
            var cells = lookup(table,key);
            return cells != null && cells.Count > last ? cells : throw new InvalidDataException($"missing fury data {table}/{key}");
        }
        static int Number(string raw) => KeyIndex.Decimal(raw) ?? throw new InvalidDataException("invalid fury number");
        var group = Read(190,Id,21);
        var methods = group[2].Split('*').Select(k=>Read(191,Number(k),6)).ToArray();
        var first = methods[0];
        if (first.Count <= 20 || Number(first[20]) != 100) throw new InvalidDataException("invalid fury probability");
        var events = first[2].Split('*').Select(k=>Read(192,Number(k),6)).ToArray();
        var gains = events.Where(e=>e[2]=="20010" && e[4]=="1" && e[6]=="1").ToArray();
        var applies = events.Where(e=>e[2]=="10001" && e[1]=="4" && e[4]=="3").ToArray();
        if (gains.Length!=1 || applies.Length!=1) throw new InvalidDataException("expected one fury gain and application");
        int state = Number(first[19]);
        var data = Read(204,Number(Read(205,state,3)[3]),15);
        int interval = Number(data[10]), duration = Number(data[2]);
        if (interval <= 0 || duration <= 0) throw new InvalidDataException("invalid fury timing");
        return new(Number(group[20]),Number(group[21]),Number(gains[0][3])*step,
            checked(Number(first[6])+Number(applies[0][3]))*step,state,Number(gains[0][5]),interval,
            Number(data[15]),duration,methods.Sum(m=>Number(m[6]))*step);
    }
}
