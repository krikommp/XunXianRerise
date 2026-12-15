using System.Globalization;
using System.Text;

namespace Server;

// One world is owned by one worker loop. No request may observe an unflushed change.
public sealed partial class World : IDisposable
{
    private sealed class Actor(ulong id, ulong account)
    {
        public readonly ulong Id = id, Account = account;
        public ulong Generation, Revision;
        public int X, Y;
        public float[]? Exact;
        public Role Role = null!; // Position-only actors have no avatar.
        public bool Online;
        public ExpressionState Expressions = new();
        public readonly HashSet<(uint Id, uint Generation)> Threats = [];
        public readonly Dictionary<(bool Fee, ulong Operation), (string Command, string Result)> Receipts = [];
    }

    private readonly SortedDictionary<ulong, Actor> actors = [];
    private readonly Journal journal;
    private bool duplicate;
    private readonly ushort radius;
    internal SceneTimers Timers { get; } = new(KeyIndex.FromEnvironment());
    internal WorldClock Clock { get; } = new();

    public World(string journalPath, ushort radius = 0) : this(journalPath, radius, null) { }

    internal World(string journalPath, ushort radius, Func<ulong, byte[]>? seeds)
    {
        loadSeed = seeds;
        this.radius = radius;
        journal = new(journalPath, command =>
        {
            var w = command.Split(' ');
            if (w[0] == "save-edit" && loadSeed != null) { ApplySaveEdit(w); return; }
            Require(Durable(w[0]));
            Dispatch(w);
        });
        foreach (var actor in actors.Values) actor.Online = false;
    }

    public void Dispose() => journal.Dispose();
    private static InvalidOperationException Error(string code = "malformed") => new(code);
    private static void Require(bool condition, string code = "malformed")
    {
        if (!condition) throw Error(code);
    }
    private static ushort U(string s) => ushort.Parse(s, CultureInfo.InvariantCulture);
    private static uint N(string s) => uint.Parse(s, CultureInfo.InvariantCulture);
    private static ulong L(string s) => ulong.Parse(s, CultureInfo.InvariantCulture);
    private static int I(string s) => int.Parse(s, CultureInfo.InvariantCulture);
    private static float F(string s) => float.Parse(s, NumberStyles.Float, CultureInfo.InvariantCulture);
    private static bool Flag(string s) => s switch { "0" => false, "1" => true, _ => throw Error() };
    private static string Xyz(float[] p) => string.Join(' ', p.Select(TrialFloat));
    private static void Place(Actor actor, float[] p)
    {
        Require(float.IsFinite(p[1]), "world:InvalidPosition");
        var x = TrialCoordinate(p[0]);
        var y = TrialCoordinate(p[2]);
        (actor.X, actor.Y, actor.Exact) = (x, y, p);
    }

    private Actor Owned(ulong id, ulong account)
    {
        if (!actors.TryGetValue(id, out var a)) throw Error("world:UnknownCharacter");
        Require(a.Account == account, "world:WrongAccount");
        return a;
    }

    public bool Active(ulong id, ulong generation) => !journal.Faulted && IsMember(id, generation);
    private bool IsMember(ulong id, ulong generation) => actors.TryGetValue(id, out var a) && a.Online && a.Generation == generation;
    private Actor Member(ulong id, ulong generation)
    {
        Require(IsMember(id, generation), "world:StaleSession");
        return actors[id];
    }
    private static Role Profile(Actor a) => a.Role ?? throw Error("world:MissingRoleProfile");
    public ulong Balance(ulong id, ulong generation)
    {
        Require(!journal.Faulted, "world_io");
        return Profile(Member(id, generation)).Currency;
    }

    public void Debit(ulong id, ulong generation, ulong amount)
    {
        Require(!journal.Faulted, "world_io");
        var a = Member(id, generation);
        string command = $"fee {id} {generation} {a.Revision} {generation} {amount}";
        Dispatch(command.Split(' '));
        journal.Append(command);
    }

    private static bool Durable(string name) => name is "create" or "create-basic" or "create-positioned" or "create-configured" or "enter"
        or "define-loadout" or "loadout-item" or "loadout-attribute" or "loadout-spawn" or "loadout-skill" or "loadout-shortcut"
        or "define-quest" or "define-skill" or "define-cast-timing" or "spawn" or "spawn3" or "respawn"
        or "move" or "move3" or "role-action" or "trial-action" or "cast-action" or "fee";

    internal string WorkerRequest(string command)
    {
        // Replay helpers and direct debits are not part of the pipe protocol.
        var fields = command.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);
        if (fields is ["create-basic" or "snapshot", ..] or ["role-action", _, _, _, _, "debit", ..])
            return "ERR malformed";
        return Execute(command);
    }

    public string Execute(string command)
    {
        if (journal.Faulted) return "ERR world_io";
        try
        {
            Require(Encoding.UTF8.GetByteCount(command) <= 1024 && !command.Contains('\0'));
            var w = command.Split([' ', '\t', '\r', '\n', '\f', '\v'], StringSplitOptions.RemoveEmptyEntries);
            Require(w.Length > 0 && w[0] != "fee");
            if (Timers.Execute(this, Clock, w) is string response) return response;
            var result = Dispatch(w);
            if (Durable(w[0]) && !duplicate) journal.Append(string.Join(' ', w));
            return result.Length == 0 ? "OK" : "OK " + result;
        }
        catch (InvalidOperationException ex) { return "ERR " + ex.Message; }
        catch (IOException) { return "ERR world_io"; }
        catch (Exception ex) when (ex is FormatException or OverflowException or IndexOutOfRangeException or ArgumentOutOfRangeException)
        { return "ERR malformed"; }
    }

    private string Dispatch(string[] w)
    {
        duplicate = false;
        switch (w[0])
        {
            case "create": case "create-configured": case "create-basic": case "create-positioned":
            {
                Require(w.Length == (w[0] switch { "create" => 17, "create-configured" => 4, "create-basic" => 5, _ => 6 }));
                var a = new Actor(L(w[1]), L(w[2]));
                Require(!actors.ContainsKey(a.Id), "world:CharacterExists");
                if (w[0] == "create-positioned") Place(a, [F(w[3]), F(w[4]), F(w[5])]);
                else if (w[0] == "create-basic") (a.X, a.Y) = (I(w[3]), I(w[4]));
                else
                {
                    (a.X, a.Y, a.Role) = CreateRole(w);
                    a.Exact = a.Role.Anchor;
                }
                actors.Add(a.Id, a);
                return "";
            }
            case "preview": case "position3": case "enter":
            {
                Require(w.Length == (w[0] == "enter" ? 4 : 3));
                var a = Owned(L(w[1]), L(w[2]));
                if (w[0] == "position3") return $"{a.Generation} {a.Revision} {Xyz(a.Exact ?? throw Error("world:MissingPosition3"))}";
                if (w[0] == "preview")
                {
                    var r = Profile(a);
                    return $"{r.Model} {r.Career} {(a.Generation == 0 ? 0 : r.Level)} {a.Generation}";
                }
                Require(a.Generation == L(w[3]), "world:GenerationConflict");
                Require(a.Generation != ulong.MaxValue, "world:CounterExhausted");
                a.Expressions = new();
                a.Online = true;
                a.Threats.Clear();
                CancelWindup(a.Id);
                return (++a.Generation).ToString();
            }
            case "define-loadout": case "loadout-item": case "loadout-attribute": case "loadout-spawn": case "loadout-skill": case "loadout-shortcut":
                return Loadout(w);
            case "define-quest": case "define-skill": case "define-cast-timing": case "spawn": case "spawn3": case "respawn":
            case "monster": case "monster-state": case "cast-method-jump": case "physical-noncritical": case "spell-noncritical":
            case "ground-cast": case "prepare-experience-item":
                return Trial(w, null);
        }
        Require(w[0] switch
        {
            "leave" or "nearby" or "snapshot" or "role" or "bag" or "attributes" or "skills" or "shortcuts" or "settle-fight" or "cast-schedule" or "bag-capacity" or "spawn-anchor" => w.Length == 3,
            "expression" or "item" or "quest" => w.Length == 4,
            "fight-hit" or "fee" => w.Length == 6,
            "role-action" or "trial-action" or "cast-action" => w.Length >= 7,
            "move" => w.Length == 7,
            "move3" => w.Length == 8,
            _ => false
        });
        var actor = Member(L(w[1]), L(w[2]));
        switch (w[0])
        {
            case "leave": actor.Online = false; actor.Threats.Clear(); return "";
            case "snapshot": return $"{actor.Revision} {actor.X} {actor.Y}";
            case "nearby": return string.Join(' ', Visible(actor, false).Where(a => a.Role != null).Select(a =>
                $"{a.Id}:{a.X}:{a.Y}:{a.Role.Model}:{a.Role.Career}:{a.Role.Level}:{a.Role.Weapon}:{a.Role.Outfit}"));
            case "expression":
                var code = U(w[3]);
                Require(code != 0, "world:InvalidExpression");
                return $"{actor.Id} {code} {string.Join(' ', Visible(actor, true).Select(a => a.Id))}";
            case "fight-hit":
                var target = (N(w[3]), N(w[4]));
                if (Flag(w[5])) actor.Threats.Add(target);
                else foreach (var other in actors.Values) other.Threats.Remove(target);
                return "";
            case "settle-fight": return actor.Threats.Count == 0 ? "0" : "1";
            case "move": case "move3": case "role-action": case "trial-action": case "cast-action": case "fee":
                return Mutate(actor, w);
            default:
                Profile(actor);
                return w[0] is "quest" or "cast-schedule" ? Trial(w, actor) : RoleQuery(w, actor);
        }
    }

    private IEnumerable<Actor> Visible(Actor observer, bool precise)
    {
        foreach (var a in actors.Values)
        {
            if (!a.Online) continue;
            double x = (double)a.X - observer.X, y = (double)a.Y - observer.Y;
            if (precise && a.Exact is { } p && observer.Exact is { } origin)
                (x, y) = ((double)p[0] - origin[0], (double)p[2] - origin[2]);
            if (x * x + y * y <= (double)radius * radius) yield return a;
        }
    }

    private string Mutate(Actor a, string[] w)
    {
        var revision = L(w[3]);
        var key = (w[0] == "fee", L(w[4]));
        // A retry from a later session must identify the original change, including its expected revision.
        string argument = w[0] switch
        {
            "move" => $"{I(w[5])} {I(w[6])}",
            "move3" => Xyz([F(w[5]), F(w[6]), F(w[7])]),
            _ => string.Join(' ', w[5..].Select(token => ulong.TryParse(token, out var n) ? n.ToString() : token))
        };
        var signature = $"{w[0]} {revision} {argument}";
        if (a.Receipts.TryGetValue(key, out var prior))
        {
            Require(prior.Command == signature, "world:OperationConflict");
            duplicate = true;
            return prior.Result;
        }
        Require(a.Revision == revision, "world:RevisionConflict");
        Require(revision < ulong.MaxValue, "world:CounterExhausted");
        if (w[0] is "move" or "move3")
        {
            if (w[0] == "move3") Place(a, [F(w[5]), F(w[6]), F(w[7])]);
            else (a.X, a.Y, a.Exact) = (I(w[5]), I(w[6]), null);
            a.Expressions.Interrupt();
            CancelWindup(a.Id);
        }
        else
        {
            var role = Profile(a);
            if (w[0] == "fee")
            {
                var amount = L(w[5]);
                Require(amount > 0 && key.Item2 == a.Generation && amount <= role.Currency, "role:InsufficientBound");
                role.Currency -= amount;
            }
            else if (w[0] == "role-action") RoleQuery(w, a);
            else Trial(w, a);
        }
        a.Revision++;
        var result = w[0] == "move3" ? $"{a.Revision} {Xyz(a.Exact!)}" : $"{a.Revision} {a.X} {a.Y}";
        a.Receipts.Add(key, (signature, result));
        return result;
    }
}
