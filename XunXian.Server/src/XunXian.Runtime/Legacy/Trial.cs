using System.Globalization;

namespace Server;

public sealed partial class World
{
    private sealed record TrialQuest(ushort Prior, int X, int Y, ushort Monster, ushort Item, uint Experience, uint Currency);
    private sealed record TrialSkill(ushort Career, ushort Range, ushort Cost, ushort Bonus);
    private sealed record CastTiming(ushort Payment, ushort Release, ushort Speed, uint? RangeMm);
    private sealed record QuestDrop(ulong Owner, ushort Quest, ushort Item);
    private sealed record TrialMonster(ushort Template, int X, int Y, float[]? Exact, ushort MaxHealth)
    {
        public ushort Health = MaxHealth;
        public uint Generation;
        public QuestDrop? Drop;
    }

    private enum QuestStage { Accepted, DropAvailable, Ready, Complete }
    private sealed record Windup(ulong Cast, ushort Skill, uint Target, uint Generation, uint Release, uint? Payment);
    private sealed record Flight(uint Arrival, uint Target, uint Generation, ushort Damage);
    private sealed class TrialState
    {
        public readonly SortedDictionary<ushort, QuestStage> Quests = new();
        public readonly SortedDictionary<ulong, Flight> Flights = new();
        public uint LastStep;
        public Windup? Active;

        public string Schedule()
        {
            var active = Active is { } c ? $"{c.Cast}:{c.Release}:{c.Payment?.ToString() ?? "paid"}" : "none";
            return string.Join(" ", Flights.Select(f => $"{f.Key}:{f.Value.Arrival}").Prepend($"{LastStep} {active}"));
        }
    }

    private readonly Dictionary<ushort, TrialQuest> trialQuests = new();
    private readonly Dictionary<ushort, TrialSkill> trialSkills = new();
    private readonly Dictionary<ushort, CastTiming> castTimings = new();
    private readonly Dictionary<uint, TrialMonster> trialMonsters = new();
    private readonly Dictionary<ulong, TrialState> trials = new();

    private void CancelWindup(ulong id)
    {
        if (trials.TryGetValue(id, out var state)) state.Active = null;
    }

    private string Trial(string[] w, Actor? a)
    {
        Require(w.Length > 0);
        switch (w[0])
        {
            case "define-quest" when w.Length == 9:
            {
                var id = U(w[1]);
                var q = new TrialQuest(U(w[2]), I(w[3]), I(w[4]), U(w[5]), U(w[6]), N(w[7]), N(w[8]));
                Require(id != 0 && (q.Prior == 0 || trialQuests.ContainsKey(q.Prior)) &&
                    (q.Monster == 0) == (q.Item == 0), "trial:InvalidDefinition");
                Require(trialQuests.TryAdd(id, q), "trial:AlreadyRegistered");
                return "";
            }
            case "define-skill" when w.Length == 6:
            {
                var id = U(w[1]);
                var skill = new TrialSkill(U(w[2]), U(w[3]), U(w[4]), U(w[5]));
                Require(id != 0 && skill.Range != 0 && skill.Bonus != 0, "trial:InvalidDefinition");
                Require(trialSkills.TryAdd(id, skill), "trial:AlreadyRegistered");
                return "";
            }
            case "define-cast-timing" when w.Length is 5 or 6:
            {
                var id = U(w[1]);
                var timing = new CastTiming(U(w[2]), U(w[3]), U(w[4]), w.Length == 6 ? N(w[5]) : null);
                Require(trialSkills.ContainsKey(id) && timing.Release > 0 && timing.Payment <= timing.Release &&
                    timing.RangeMm != 0, "trial:InvalidDefinition");
                Require(castTimings.TryAdd(id, timing), "trial:AlreadyRegistered");
                return "";
            }
            case "spawn" when w.Length == 6:
            case "spawn3" when w.Length == 7:
            {
                var id = N(w[1]);
                var template = U(w[2]);
                var hp = U(w[^1]);
                float[]? exact = w.Length == 7 ? new[] { F(w[3]), F(w[4]), F(w[5]) } : null;
                if (exact != null) Require(float.IsFinite(exact[1]), "world:InvalidPosition");
                int x = exact == null ? I(w[3]) : TrialCoordinate(exact[0]);
                int y = exact == null ? I(w[4]) : TrialCoordinate(exact[2]);
                Require(id != 0 && template != 0 && hp != 0, "trial:InvalidDefinition");
                Require(trialMonsters.TryAdd(id, new TrialMonster(template, x, y, exact, hp)), "trial:AlreadyRegistered");
                return "";
            }
            case "respawn" when w.Length == 3:
            {
                var id = N(w[1]);
                var generation = N(w[2]);
                var m = GetTrialMonster(id);
                Require(m.Generation == generation, "trial:MonsterGenerationChanged");
                Require(m.Health == 0, "trial:MonsterStillAlive");
                Require(m.Drop == null, "trial:DropStillReserved");
                Require(generation < uint.MaxValue, "trial:MonsterGenerationExhausted");
                m.Generation++;
                m.Health = m.MaxHealth;
                return "";
            }
            case "monster" or "monster-state" when w.Length == 2:
            {
                var m = GetTrialMonster(N(w[1]));
                var status = $"{m.Health} {m.Drop?.Owner.ToString() ?? "none"}";
                if (w[0] == "monster") return status;
                var position = m.Exact == null ? "none" : string.Join(" ", m.Exact.Select(TrialFloat));
                return $"{m.Generation} {status} {position}";
            }
            case "cast-method-jump" when w.Length == 3:
            {
                int seed = I(w[1]), chance = U(w[2]);
                Require(seed >= 0 && chance <= 100);
                const int mask = 123459876;
                int state = seed ^ mask;
                int next = 16807 * (state % 127773) - 2836 * (state / 127773);
                if (next < 0) next += int.MaxValue;
                return (next ^ mask) % 10000 < chance * 100 ? "1" : "0";
            }
            case "physical-noncritical" when w.Length == 8:
            {
                return SkillDamage.Physical(N(w[1]), U(w[2]), N(w[3]), U(w[4]), N(w[5]), U(w[6]), U(w[7])).ToString();
            }
            case "spell-noncritical" when w.Length == 9:
            {
                return SkillDamage.Spell(N(w[1]), U(w[2]), N(w[3]), U(w[4]), U(w[5]), N(w[6]), U(w[7]), U(w[8])).ToString();
            }
            case "ground-cast" when w.Length == 9:
            {
                var p = w.Skip(1).Select(F).ToArray();
                Require(p.All(float.IsFinite) && p.Skip(4).All(v => v >= 0));
                float distance = TrialDistance((double)p[2] - p[0], (double)p[3] - p[1]);
                float effective = distance - p[4] - p[5];
                double steps = p[7] == 0 ? 0 : Math.Max(1, Math.Truncate((double)distance / p[7]));
                Require(float.IsFinite(distance) && steps <= uint.MaxValue);
                return $"{(effective <= p[6] ? 1 : 0)} {(uint)steps}";
            }
            case "prepare-experience-item" when w.Length == 7:
            {
                int current = I(w[1]), grant = I(w[2]), limit = I(w[3]), threshold = I(w[4]);
                ushort count = U(w[5]);
                bool retain = Flag(w[6]);
                long total = (long)current + grant;
                if (current < 0 || grant <= 0 || grant >= limit || count == 0 || total >= threshold) return "none";
                return $"{total} {count - (retain ? 0 : 1)}";
            }
            case "quest" when w.Length == 4 && a != null:
            {
                ushort id = U(w[3]);
                return trials.TryGetValue(a.Id, out var state) && state.Quests.TryGetValue(id, out var stage)
                    ? stage.ToString() : "absent";
            }
            case "cast-schedule" when w.Length == 3 && a != null:
                return trials.GetValueOrDefault(a.Id)?.Schedule() ?? "0 none";
            case "trial-action" or "cast-action" when w.Length >= 7 && a != null:
            {
                var state = trials.GetValueOrDefault(a.Id) ?? new TrialState();
                if (w[0] == "trial-action") ApplyTrialAction(w, a, state);
                else ApplyCastAction(w, a, state);
                trials[a.Id] = state;
                return "";
            }
            default: throw Error();
        }
    }

    private static int TrialCoordinate(float value)
    {
        double rounded = Math.Round((double)value, MidpointRounding.AwayFromZero);
        Require(rounded >= int.MinValue && rounded <= int.MaxValue, "world:InvalidPosition");
        return (int)rounded;
    }

    // Rust's Display prints the shortest round-trip digits without an exponent.
    private static string TrialFloat(float value)
    {
        string text = value.ToString("R", CultureInfo.InvariantCulture);
        int e = text.IndexOf('E');
        if (e < 0) return text;
        int point = 1 + int.Parse(text[(e + 1)..], CultureInfo.InvariantCulture);
        string digits = text[..e].TrimStart('-').Replace(".", "");
        string mantissa = point <= 0 ? "0." + new string('0', -point) + digits :
            point >= digits.Length ? digits.PadRight(point, '0') : digits.Insert(point, ".");
        return value < 0 ? "-" + mantissa : mantissa;
    }

    private static float TrialDistance(double x, double z) => (float)double.Hypot(x, z);

    private static float HorizontalDistance(Actor a, TrialMonster m) => TrialDistance(
        (m.Exact?[0] ?? m.X) - (a.Exact?[0] ?? a.X), (m.Exact?[2] ?? m.Y) - (a.Exact?[2] ?? a.Y));

    private static void RequireTrialRange(Actor a, int x, int y, ushort radius = 3)
    {
        Int128 dx = (Int128)a.X - x, dy = (Int128)a.Y - y;
        Require(dx * dx + dy * dy <= (Int128)radius * radius, "trial:OutOfRange");
    }

    private TrialMonster GetTrialMonster(uint target) =>
        trialMonsters.GetValueOrDefault(target) ?? throw Error("trial:UnknownMonster");

    private TrialQuest QuestAt(Actor a, ushort id)
    {
        var quest = trialQuests.GetValueOrDefault(id) ?? throw Error("trial:UnknownQuest");
        RequireTrialRange(a, quest.X, quest.Y);
        return quest;
    }

    private void ApplyTrialAction(string[] w, Actor a, TrialState state)
    {
        var role = a.Role;
        var quests = state.Quests;
        switch (w[5])
        {
            case "accept" when w.Length == 7:
            {
                var id = U(w[6]);
                var quest = QuestAt(a, id);
                Require(quest.Prior == 0 || quests.GetValueOrDefault(quest.Prior) == QuestStage.Complete,
                    "trial:UnmetPrerequisite");
                Require(!quests.ContainsKey(id), "trial:QuestAlreadyAccepted");
                if (quest.Monster != 0)
                    Require(!quests.Any(q => q.Value != QuestStage.Complete && trialQuests[q.Key].Monster == quest.Monster),
                        "trial:ConflictingObjective");
                quests.Add(id, quest.Monster == 0 ? QuestStage.Ready : QuestStage.Accepted);
                break;
            }
            case "cast" when w.Length == 8:
            {
                var id = U(w[6]);
                var target = N(w[7]);
                Require(!castTimings.ContainsKey(id), "trial:TimedCastRequired");
                var (skill, monster) = CheckTrialCast(a, id, target);
                Require(role.Energy >= skill.Cost, "trial:InsufficientEnergy");
                role.Energy -= skill.Cost;
                ApplyTrialDamage(a.Id, state, monster, TrialDamage(a, skill));
                break;
            }
            case "pickup" when w.Length == 7:
            {
                var monster = GetTrialMonster(N(w[6]));
                var drop = monster.Drop ?? throw Error("trial:DropUnavailable");
                Require(drop.Owner == a.Id && quests.GetValueOrDefault(drop.Quest) == QuestStage.DropAvailable,
                    "trial:DropUnavailable");
                RequireTrialRange(a, monster.X, monster.Y);
                role.AddQuestItem(drop.Quest, drop.Item);
                quests[drop.Quest] = QuestStage.Ready;
                monster.Drop = null;
                break;
            }
            case "turn-in" when w.Length == 7:
            {
                var id = U(w[6]);
                var quest = QuestAt(a, id);
                Require(quests.GetValueOrDefault(id) == QuestStage.Ready, "trial:QuestNotReady");
                Require(role.Experience <= ulong.MaxValue - quest.Experience && role.Currency <= ulong.MaxValue - quest.Currency,
                    "trial:RewardOverflow");
                if (quest.Item != 0) role.RemoveQuestItem(id, quest.Item);
                quests[id] = QuestStage.Complete;
                role.Experience += quest.Experience;
                role.Currency += quest.Currency;
                break;
            }
            default: throw Error();
        }
    }

    private (TrialSkill, TrialMonster) CheckTrialCast(Actor a, ushort id, uint target)
    {
        var skill = trialSkills.GetValueOrDefault(id) ?? throw Error("trial:SkillUnavailable");
        bool matches = skill.Career == a.Role.Career;
        Require(a.Role.Skills is { } learned ? (skill.Career == 0 || matches) && learned.Contains(id)
            : skill.Career != 0 && matches, "trial:SkillUnavailable");
        var monster = GetTrialMonster(target);
        Require(monster.Health != 0, "trial:MonsterDead");
        if (castTimings.GetValueOrDefault(id)?.RangeMm is uint range)
            Require(HorizontalDistance(a, monster) <= range / 1000f, "trial:OutOfRange");
        else RequireTrialRange(a, monster.X, monster.Y, skill.Range);
        return (skill, monster);
    }

    private static ushort TrialDamage(Actor a, TrialSkill skill) =>
        (ushort)Math.Min(ushort.MaxValue, a.Role.Power + skill.Bonus);

    private void ApplyTrialDamage(ulong owner, TrialState state, TrialMonster monster, ushort damage)
    {
        monster.Health = (ushort)Math.Max(0, monster.Health - damage);
        if (monster.Health != 0) return;
        foreach (var (id, stage) in state.Quests)
        {
            if (stage != QuestStage.Accepted) continue;
            var quest = trialQuests[id];
            if (quest.Monster != monster.Template) continue;
            state.Quests[id] = QuestStage.DropAvailable;
            monster.Drop = new QuestDrop(owner, id, quest.Item);
            break;
        }
    }

    private static uint TrialDeadline(uint start, uint delay)
    {
        Require(delay <= uint.MaxValue - start, "trial:StepOverflow");
        return start + delay;
    }

    private static uint ProjectileSteps(Actor a, TrialMonster monster, ushort speed)
    {
        float steps = MathF.Truncate(HorizontalDistance(a, monster) / (speed / 1000f));
        Require(steps < (float)uint.MaxValue, "trial:StepOverflow");
        return Math.Max(1u, (uint)steps);
    }

    private void ApplyCastAction(string[] w, Actor a, TrialState state)
    {
        var action = w[5];
        Require(action == "start" ? w.Length == 9 : w.Length == 8 && action is "pay" or "release" or "impact");
        var cast = L(action == "start" ? w[4] : w[6]);
        ushort skillId = action == "start" ? U(w[6]) : (ushort)0;
        uint target = action == "start" ? N(w[7]) : 0;
        uint step = N(w[^1]);
        Require(step >= state.LastStep, "trial:StepWentBackwards");
        switch (action)
        {
            case "start":
            {
                if (state.Active is { } prior)
                {
                    var previous = GetTrialMonster(prior.Target);
                    Require(previous.Health == 0 || previous.Generation != prior.Generation, "trial:CastInProgress");
                }
                var timing = castTimings.GetValueOrDefault(skillId) ?? throw Error("trial:MissingCastTiming");
                var (skill, monster) = CheckTrialCast(a, skillId, target);
                Require(a.Role.Energy >= skill.Cost, "trial:InsufficientEnergy");
                state.Active = new Windup(cast, skillId, target, monster.Generation,
                    TrialDeadline(step, timing.Release), TrialDeadline(step, timing.Payment));
                break;
            }
            case "pay":
            {
                var active = state.Active ?? throw Error("trial:CastUnavailable");
                Require(active.Cast == cast, "trial:CastUnavailable");
                uint due = active.Payment ?? throw Error("trial:CostAlreadyPaid");
                Require(step >= due, "trial:StepTooEarly");
                uint release = TrialDeadline(active.Release, step - due);
                Require(GetTrialMonster(active.Target).Generation == active.Generation, "trial:MonsterGenerationChanged");
                var (skill, _) = CheckTrialCast(a, active.Skill, active.Target);
                Require(a.Role.Energy >= skill.Cost, "trial:InsufficientEnergy");
                a.Role.Energy -= skill.Cost;
                state.Active = active with { Payment = null, Release = release };
                break;
            }
            case "release":
            {
                var active = state.Active ?? throw Error("trial:CastUnavailable");
                Require(active.Cast == cast, "trial:CastUnavailable");
                Require(step >= active.Release, "trial:StepTooEarly");
                Require(active.Payment == null, "trial:CostNotPaid");
                Require(GetTrialMonster(active.Target).Generation == active.Generation, "trial:MonsterGenerationChanged");
                var (skill, monster) = CheckTrialCast(a, active.Skill, active.Target);
                var damage = TrialDamage(a, skill);
                var speed = castTimings[active.Skill].Speed;
                if (speed == 0) ApplyTrialDamage(a.Id, state, monster, damage);
                else
                {
                    // Resolve travel and overflow before committing the release.
                    uint arrival = TrialDeadline(step, ProjectileSteps(a, monster, speed));
                    state.Flights[cast] = new Flight(arrival, active.Target, active.Generation, damage);
                }
                state.Active = null;
                break;
            }
            case "impact":
            {
                var flight = state.Flights.GetValueOrDefault(cast) ?? throw Error("trial:CastUnavailable");
                Require(step >= flight.Arrival, "trial:StepTooEarly");
                var monster = GetTrialMonster(flight.Target);
                if (monster.Health != 0 && monster.Generation == flight.Generation)
                    ApplyTrialDamage(a.Id, state, monster, flight.Damage);
                state.Flights.Remove(cast);
                break;
            }
        }
        state.LastStep = step;
    }
}
