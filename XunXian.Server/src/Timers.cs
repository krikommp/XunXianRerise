using System.Globalization;
using System.Numerics;

namespace Server;

internal static class Washi
{
    public readonly record struct Player(int Money, int Bound, int LastServer, int BondServer);
    public abstract record Effect;
    public sealed record Debit(int Delta, int LogType, int LogSub, int BoundFlag) : Effect;
    public sealed record ChangeServer(int Server) : Effect;
    public sealed record Message(int Talk, int Amount, uint DelaySteps) : Effect;

    public static void SubMoney(Player player, int currentServer, int fee, Func<Effect, bool> host)
    {
        if (fee <= 0) return;
        if (unchecked(player.Money + player.Bound) < fee)
        {
            host(new ChangeServer(player.LastServer));
            // Both transfers use the server sampled before the first transfer.
            host(new ChangeServer(currentServer == player.LastServer ? player.BondServer : player.LastServer));
            host(new Message(198, fee, 50));
        }
        else if (host(new Debit(-fee, 1062, 79, 1)))
        {
            host(new Message(196, fee, 0));
        }
    }

    public static string ChargeBound(World world, ulong id, ulong generation, int fee)
    {
        if (fee <= 0) return "fee_disabled";
        ulong bound;
        try { bound = world.Balance(id, generation); }
        catch (InvalidOperationException) { return "role_missing"; }
        if (bound > int.MaxValue) return "balance_out_of_range";
        // Roles only store bound currency and have no transfer destination.
        if (bound < (ulong)fee) return "insufficient_bound";

        var status = "debit_failed";
        SubMoney(new Player(0, (int)bound, 0, 0), 0, fee, effect =>
        {
            switch (effect)
            {
                case Debit debit:
                    try { world.Debit(id, generation, (ulong)-debit.Delta); }
                    catch (InvalidOperationException) { return false; }
                    catch (IOException) { return false; }
                    return true;
                case Message { Talk: 196 }:
                    status = "paid";
                    return true;
                default:
                    return false;
            }
        });
        return status;
    }
}

internal readonly record struct SceneMessage(ulong Player, ulong Generation, int Talk, int Amount);

internal sealed class SceneTimers
{
    private const int WashiSlot = 1;
    private const uint WashiReady = 999;
    private abstract record Callback;
    private sealed record Write(int Slot, uint Value) : Callback;
    private sealed record Entry(ulong Player, ulong Generation, int Key, int Slot, uint Expected, bool Automatic) : Callback;
    private sealed record Notice(ulong Player, ulong Generation, int Amount) : Callback;
    private readonly record struct Timer(ulong Id, uint Due, Callback? Action);

    private readonly KeyIndex? definitions;
    private readonly List<Timer> pending = new();
    private readonly List<SceneMessage> messages = new();
    private readonly uint[] words = new uint[100];
    private ulong lastId;

    public SceneTimers(KeyIndex? definitions = null) => this.definitions = definitions;

    public (ulong Id, uint Due)? StartWashi(uint tick) => ScheduleWrite(tick, 15_000, WashiSlot, WashiReady);

    public (ulong Id, uint Due)? EnterWashi(uint tick, ulong id, ulong generation) =>
        Enqueue(tick, 25, new Entry(id, generation, 481, WashiSlot, WashiReady, true));

    public (ulong Id, uint Due)? Schedule(uint tick, uint steps) => Enqueue(tick, steps, null);

    private (ulong Id, uint Due)? Enqueue(uint tick, uint steps, Callback? action)
    {
        ulong delay = (ulong)steps * WorldClock.StepMs;
        if (delay > int.MaxValue || lastId == ulong.MaxValue) return null;
        uint due = unchecked(tick + (uint)delay);
        pending.Add(new Timer(++lastId, due, action));
        return (lastId, due);
    }

    public uint? Word(int slot) => slot >= 0 && slot < words.Length ? words[slot] : null;

    public (ulong Id, uint Due)? ScheduleWrite(uint tick, uint steps, int slot, long value) =>
        Word(slot) is null ? null : Enqueue(tick, steps, new Write(slot, unchecked((uint)value)));

    public (ulong Id, uint Due)? ScheduleEntry(uint tick, uint steps, ulong id, ulong generation,
        int key, int slot, uint expected) => Word(slot) is null ? null :
        Enqueue(tick, steps, new Entry(id, generation, key, slot, expected, false));

    public IEnumerable<SceneMessage> DrainMessages()
    {
        var result = messages.ToArray();
        messages.Clear();
        return result;
    }

    public List<string> Poll(uint sample, Frame frame, World world, int? fee = null) =>
        Dispatch(sample, frame, world.Active, fee, world);

    internal List<string> Dispatch(uint sample, Frame frame, Func<ulong, ulong, bool> active,
        int? fee = null, World? world = null)
    {
        var events = new List<string>();
        if (frame.Steps == 0 || pending.Count == 0) return events;

        // Deadlines use the sampled tick even when catch-up changes the logical clock base.
        var ready = new List<(int Delta, Timer Timer)>();
        pending.RemoveAll(timer =>
        {
            int delta = unchecked((int)(timer.Due - sample));
            if (delta > 0) return false;
            ready.Add((delta, timer));
            return true;
        });
        ready.Sort((a, b) => a.Delta != b.Delta ? a.Delta.CompareTo(b.Delta) : a.Timer.Id.CompareTo(b.Timer.Id));
        foreach (var (_, timer) in ready)
        {
            switch (timer.Action)
            {
                case Write write:
                    words[write.Slot] = write.Value;
                    events.Add(timer.Id.ToString());
                    break;
                case Notice notice:
                    if (!active(notice.Player, notice.Generation))
                    {
                        events.Add($"{timer.Id}=player_unavailable");
                        break;
                    }
                    messages.Add(new SceneMessage(notice.Player, notice.Generation, 198, notice.Amount));
                    events.Add($"{timer.Id}=notice");
                    break;
                case Entry entry:
                    string state;
                    if (!active(entry.Player, entry.Generation)) state = "player_unavailable";
                    else if (definitions?.Unique(entry.Key) != true) state = "definition_missing";
                    else if (words[entry.Slot] != entry.Expected) state = "flag_not_enabled";
                    else if (entry.Automatic && fee is int amount && world != null)
                    {
                        state = Washi.ChargeBound(world, entry.Player, entry.Generation, amount);
                        if (state == "paid")
                            messages.Add(new SceneMessage(entry.Player, entry.Generation, 196, amount));
                        else if (state == "insufficient_bound")
                            Enqueue(sample, 50, new Notice(entry.Player, entry.Generation, amount));
                    }
                    else state = "guards_passed";
                    events.Add($"{timer.Id}={state}");
                    break;
                default:
                    events.Add(timer.Id.ToString());
                    break;
            }
        }
        return events;
    }

    private static T Number<T>(string text) where T : IBinaryInteger<T>, IMinMaxValue<T>
    {
        // Rust rejects even -0 for unsigned fields.
        if (text.Contains('\0') || (T.MinValue == T.Zero && text.StartsWith('-'))) throw new FormatException();
        return T.Parse(text, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture);
    }

    private static bool Flag(string value) => value switch
    {
        "0" => false, "1" => true, _ => throw new FormatException()
    };

    private static uint? Sample(string value) => value == "-" ? null : Number<uint>(value);

    private static string Reply((ulong Id, uint Due)? timer) =>
        timer is { } t ? $"OK {t.Id} {t.Due}" : "ERR malformed";

    public string? Execute(World world, WorldClock clock, string[] words)
    {
        try
        {
            switch (words)
            {
                case ["entry-check", var now, var steps, var player, var generation, var key, var slot, var expected]:
                {
                    ulong id = Number<ulong>(player), gen = Number<ulong>(generation);
                    if (!world.Active(id, gen)) return "ERR world:StaleSession";
                    return Reply(ScheduleEntry(Number<uint>(now), Number<uint>(steps), id, gen,
                        Number<int>(key), checked((int)Number<uint>(slot)), Number<uint>(expected)));
                }
                case ["scene-word", var slot]:
                    return Word(checked((int)Number<uint>(slot))) is uint value ? $"OK {value}" : "ERR malformed";
                case ["scene-write", var now, var steps, var slot, var raw]:
                    return Reply(ScheduleWrite(Number<uint>(now), Number<uint>(steps),
                        checked((int)Number<uint>(slot)), Number<long>(raw)));
                case ["scene-timer", var now, var steps]:
                    return Reply(Schedule(Number<uint>(now), Number<uint>(steps)));
                case ["world-step", var now, var stopped, var paused, var first, var cap]:
                {
                    uint sample = Number<uint>(now);
                    var frame = clock.Advance(sample, Flag(stopped), Flag(paused), Sample(first), Sample(cap));
                    string tick = frame.Tick?.ToString() ?? "-";
                    string reply = $"OK {frame.State} {tick} {frame.Entries} {frame.Steps} {frame.TotalEntries} {frame.TotalSteps}";
                    var events = Poll(sample, frame, world);
                    return events.Count == 0 ? reply : reply + " " + string.Join(" ", events);
                }
                case ["entry-check" or "scene-word" or "scene-write" or "scene-timer" or "world-step", ..]:
                    return "ERR malformed";
                default:
                    return null;
            }
        }
        catch (FormatException) { return "ERR malformed"; }
        catch (OverflowException) { return "ERR malformed"; }
    }
}
