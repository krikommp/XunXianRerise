using System.Globalization;
using Row = System.Collections.Generic.IReadOnlyList<string>;

namespace Server;

internal readonly record struct SeriesStage(double Release, double Delay, double Speed, double Radius,
    int Limit, int Physical, int Spell, int SpellBase, int State, double Knockdown, int Height,
    bool ExtraThreat, bool AtTarget);

internal readonly record struct SeriesStageRelease(int Skill, int Stage, long Target, int Generation,
    (double X, double Y, double Z) Position, double At);

internal readonly record struct SeriesDamageState(int Group, int Duration, int Interval, int Base,
    int Source, int Scaling, int Slow);

internal sealed record SeriesSkill(double Reach, int CooldownGroup, int Cooldown, int Damage, int Cost,
    double ReleaseDelay, double RepeatDelay, bool AutoApproach, int Resource, int PhysicalPercent,
    int SpellPercent, int SpellScaling, IReadOnlyList<(int Damage, int Cost)> HigherRanks)
{
    internal int Mode => 0;
    internal double CostDelay => 0;
    internal double TravelPerStep => 0;
}

internal sealed class Series
{
    private const double StepSeconds = WorldClock.StepMs / 1000.0;
    private static readonly (int Career, int Skill, int Base, int Table)[] Profiles =
    [
        (1, 2045, 2015, 190), (4, 3069, 3005, 193), (5, 4044, 4014, 184),
        (6, 4045, 4001, 184), (7, 5053, 5033, 187), (8, 5054, 5005, 187), (9, 4079, 4071, 184)
    ];
    private static readonly int[] UnitTables = [199, 226, 228, 230, 1402, 1412];

    internal Dictionary<int, SeriesStage[]> Stages { get; } = new();
    internal Dictionary<int, SeriesSkill> Skills { get; } = new();
    internal HashSet<int> Control { get; } = new();
    internal Dictionary<(int Skill, int Rank), int> ExtraThreat { get; } = new();
    internal Dictionary<(int Skill, int Branch), SeriesDamageState[]> DamageStates { get; } = new();

    private static int Number(string raw) => int.Parse(raw, CultureInfo.InvariantCulture);
    private static int Optional(string raw) => raw.Length == 0 ? 0 : Number(raw);
    private static int[] Numbers(string raw) => Array.ConvertAll(raw.Split('*'), Number);
    private static int Percent(string raw)
    {
        int value = Optional(raw);
        return value <= -100000 ? -(value + 100000) : value;
    }

    internal bool Eligible(int skill,byte[] save,FuryEligibility eligibility)
    {
        var p=Profiles.Single(x=>x.Skill==skill);
        return eligibility.Allows(save,skill,Skills[skill].HigherRanks.Count+1,p.Table,p.Base,p.Career);
    }

    internal static Series Load(ResourceCatalog catalog)
    {
        var banks=new Dictionary<int,ILookup<int,ScheduleRow>>();
        Row Read(int table,int key)
        {
            if (!banks.TryGetValue(table,out var bank))
            {
                if (!catalog.Rows.Any(r=>r.Id==table)) throw new KeyNotFoundException($"table {table}");
                bank=catalog.ReadScheduleRows(catalog.SingleRegistration(table),(_,_)=>{}).ToLookup(r=>r.EventId);
                banks.Add(table,bank);
            }
            return bank[key].SingleOrDefault()?.Cells ?? throw new KeyNotFoundException($"table {table} key {key}");
        }
        var bases=Profiles.ToDictionary(p=>(p.Career,p.Base),p=>p.Base);
        return Compile(Read,WorldDefines.MetresPerYard(catalog),bases,null,(_,_,_)=>{});
    }

    internal static Series Compile<T>(Func<int, int, Row> row, double metresPerYard,
        IDictionary<(int Career, int Skill), T> requirements,
        Func<Row, int, (double Total, double Speed)>? projectile, Action<int, Row, int> registerEffect)
    {
        var result = new Series();

        Row Event(Row method, int table, string? trigger = null)
        {
            var hits = Numbers(method[2]).Select(id => row(table, id)).Where(e =>
                (trigger == null || e[1] == trigger) &&
                (e[2] is "10001" or "10002" || trigger == null && e[2] == "20018")).ToArray();
            if (hits.Length != 1) throw new InvalidDataException($"Expected one series event in {table}");
            return hits[0];
        }

        // Missing banks and absent keys both fall through to the next registered unit table.
        (Row Unit, int Events) Unit(int id)
        {
            foreach (int bank in UnitTables)
            {
                try { return (row(bank, id), bank + 1); }
                catch (KeyNotFoundException) { }
            }
            throw new InvalidDataException($"Unknown series unit {id}");
        }

        (double Total,double Speed) Projectile(Row release)
        {
            var (unit,bank)=Unit(Number(release[4]));
            var travel=Numbers(unit[2]).Select(k=>row(bank,k)).Single(e=>e[2]=="20017");
            float speed=(float)(Number(travel[4])/10000d);
            return ((Optional(release[3])+Optional(travel[3]))*StepSeconds,speed==0 ? .01f : speed);
        }

        (double Delay, double Radius, double Speed) Geometry(int id)
        {
            var seen = new HashSet<int>();
            double speed = 0;
            while (seen.Add(id))
            {
                var (unit, events) = Unit(id);
                bool moving = unit[3] == "2";
                // Only the outermost unit can move. Nested units supply the final delay and radius.
                if (moving)
                {
                    if (seen.Count > 1) throw new InvalidDataException("Multiple moving children");
                    speed = (float)double.Parse(unit[8], CultureInfo.InvariantCulture);
                    if (speed <= 0) throw new InvalidDataException("Invalid series projectile speed");
                }
                var hit = Event(unit, events, moving ? "4" : "0");
                if (hit[2] == "10001")
                    return (moving ? 0 : Number(hit[3]) * StepSeconds, Number(hit[5]) * metresPerYard, speed);
                id = Number(hit[4]);
            }
            throw new InvalidDataException($"Cyclic series unit {id}");
        }

        void State(int key, int state, Row method)
        {
            var info = row(205, state);
            var effects = Numbers(info[3]).Where(id => id > 0).Select(id => row(204, id)).ToArray();
            if (effects.Length == 0 || method[20] != "100") throw new InvalidDataException("Invalid series effect");
            int duration = effects.Max(e => Number(e[2]));
            if (duration <= 0) throw new InvalidDataException("Invalid series duration");
            var child = effects[0];
            if (state is 9107 or 8109)
            {
                var scaling = Numbers(child[19]);
                if (scaling.Length != 2) throw new InvalidDataException("Invalid series scaling");
                result.DamageStates[(key, 0)] = [new(state, duration, Number(child[10]),
                    -Number(child[13]), scaling[0], scaling[1], 0)];
            }
            else
            {
                registerEffect(state, child, duration);
                if (info[4] is "1" or "2") result.Control.Add(state);
            }
        }

        foreach (var (career, key, baseSkill, table) in Profiles)
        {
            var group = row(table, key);
            var ranks = row(209, key);
            var ids = Numbers(group[2]);
            var start = row(table + 1, ids[0]);
            var (resource, field, column) = career == 1 ? (9, 40, 12) : (8, 39, 11);
            if (ids.Length != 4 || start[field] != "-20001" || group[6] != "72" ||
                group[10] != "2048" || group[21] != "-100300")
                throw new InvalidDataException($"Unexpected series profile {key}");

            long elapsed = Number(start[6]);
            var stages = new SeriesStage[3];
            for (int i = 0; i < stages.Length; i++)
            {
                var method = row(table + 1, ids[i + 1]);
                var hit = Event(method, table + 2);
                double release = (elapsed + Number(hit[3])) * StepSeconds;
                double delay = 0, radius = 0, speed = 0;
                if (hit[2] == "20018")
                {
                    var launch = projectile == null ? Projectile(hit) : projectile(method, table + 2);
                    release = elapsed * StepSeconds + launch.Total;
                    speed = launch.Speed;
                }
                else if (hit[2] == "10002") (delay, radius, speed) = Geometry(Number(hit[4]));
                else radius = Number(hit[5]) * metresPerYard;

                int state = Optional(method[19]);
                if (state != 0) State(key, state, method);
                bool airborne = method[16] == "5";
                int down = airborne ? Number(method[18]) : Optional(method[17]);
                stages[i] = new(release, delay, speed, radius, Number(method[11]), Percent(method[32]),
                    Percent(method[34]), method[33] is "" or "-20001" ? 0 : Number(method[33]),
                    state, down * StepSeconds, airborne ? Number(method[17]) : 0,
                    method[45] == "-20001", hit[2] == "10002" && hit[7] is "2" or "4");
                elapsed += Number(method[6]);
            }
            result.Stages[key] = stages;
            (int Damage, int Cost) Amount(int offset) =>
                (Number(ranks[offset + 7].Length == 0 ? ranks[offset + 8] : ranks[offset + 7]),
                    Number(ranks[offset + column]));
            for (int rank = 1; rank <= 3; rank++)
                result.ExtraThreat[(key, rank)] = Number(ranks[16 + 13 * (rank - 1)]);
            var first = Amount(0);
            result.Skills[key] = new(Number(start[10]) * metresPerYard, Number(group[20]), Percent(group[21]),
                first.Damage, first.Cost, stages[0].Release, elapsed * StepSeconds, (Number(group[5]) & 2) != 0,
                resource, stages.Max(s => s.Physical), stages.Max(s => s.Spell),
                ranks[2].Length == 0 ? 100 : Number(ranks[2]), [Amount(13), Amount(26)]);
            requirements[(career, key)] = requirements[(career, baseSkill)];
        }
        return result;
    }
}
