using System.Collections.Concurrent;
using System.Diagnostics;
using System.Globalization;
using System.Text;

namespace Server;

public static class Realtime
{
    private const int MaxRequestBytes = 1024;
    private static readonly Encoding Utf8 = new UTF8Encoding(false, true);

    public static int Run(string[] args)
    {
        if (args.Length != 2)
        {
            Console.Error.WriteLine("usage: realtime <journal> <visibility-radius>");
            return 1;
        }
        if (!ushort.TryParse(args[1], NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var radius) || radius == 0)
        {
            Console.Error.WriteLine("visibility radius must be a positive integer");
            return 1;
        }
        try
        {
            int? fee = WashiFee();
            var events = RealtimeEvents.FromEnvironment();
            using var world = new World(args[0], radius);
            Serve(world, fee, events);
            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine($"world worker stopped: {ex.Message}");
            return 1;
        }
    }

    private static int? WashiFee()
    {
        if (Environment.GetEnvironmentVariable("XX_SCENE_ID") != "71") return null;
        string root = Environment.GetEnvironmentVariable("XX_RESOURCE_ROOT")
            ?? throw new InvalidDataException("scene 71 requires XX_RESOURCE_ROOT");
        // Table 149 columns 28 and 29 enable Scn_Init and Scn_PlayerIn.
        foreach (var (table, key, column, expected) in new[] {
            (123, 71, 31, "washi"), (149, 79, 2, "c_washi"), (149, 79, 28, "1"), (149, 79, 29, "1") })
        {
            var value = KeyIndex.RegisteredField(root, table, key, column);
            if (value == null || !value.AsSpan().SequenceEqual(Utf8.GetBytes(expected)))
                throw new InvalidDataException($"scene 71 binding mismatch in table {table}, key {key}, column {column}");
        }
        if (Environment.GetEnvironmentVariable("XX_ENTRY_TABLE") != null)
            throw new InvalidDataException("scene 71 requires a single registered resource root");
        return WorldDefines.WashiFee(root);
    }

    // Keep partial lines off the scene thread, with backpressure and a byte limit including LF.
    private static void ReadInput(BlockingCollection<byte[]> lines)
    {
        using var input = new BufferedStream(Console.OpenStandardInput());
        while (true)
        {
            byte[] buffer = new byte[MaxRequestBytes + 1];
            int count = 0;
            while (count < buffer.Length)
            {
                int next = input.ReadByte();
                if (next == -1) break;
                buffer[count++] = (byte)next;
                if (next == '\n') break;
            }
            if (count == 0) return;
            lines.Add(buffer[..count]);
            if (count > MaxRequestBytes || buffer[count - 1] != '\n') return;
        }
    }

    private static void Serve(World world, int? fee, RealtimeEvents? events)
    {
        if (fee.HasValue && world.Timers.StartWashi(0) == null)
            throw new InvalidOperationException("scene timer unavailable");
        var lines = new BlockingCollection<byte[]>(16);
        var reader = Task.Run(() =>
        {
            try { ReadInput(lines); }
            finally { lines.CompleteAdding(); }
        });
        var start = Stopwatch.StartNew();
        world.Clock.Advance(0, false, false, null, null);
        Console.WriteLine("READY 2");
        while (true)
        {
            uint now = unchecked((uint)start.ElapsedMilliseconds);
            var frame = world.Clock.Advance(now, false, false, null, null);
            events?.Advance(frame);
            foreach (string id in world.Timers.Poll(now, frame, world, fee))
                Console.WriteLine($"EVENT timer {id}");
            foreach (var message in world.Timers.DrainMessages())
                Console.WriteLine($"EVENT message {message.Player} {message.Generation} {message.Talk} {message.Amount}");
            Console.Out.Flush();
            int wait = unchecked((int)(frame.Tick!.Value + WorldClock.StepMs - now));
            if (!lines.TryTake(out var line, wait))
            {
                if (!lines.IsCompleted) continue;
                reader.GetAwaiter().GetResult();
                return;
            }
            if (line.Length > MaxRequestBytes || line[^1] != '\n')
            {
                Console.WriteLine("ERR framing");
                return;
            }
            try
            {
                var request = Utf8.GetString(line);
                Console.WriteLine(request.TrimEnd('\r','\n') == "event-status"
                    ? events?.Status() ?? "OK disabled"
                    : Request(world, start, fee.HasValue, request));
            }
            catch (DecoderFallbackException) { Console.WriteLine("ERR malformed"); }
            Console.Out.Flush();
        }
    }

    private static string Request(World world, Stopwatch start, bool washi, string text)
    {
        // World.Execute also splits vertical tabs. Rust's ASCII whitespace excludes them.
        if (text.Contains('\v')) return "ERR malformed";
        var words = text.Split([' ', '\t', '\r', '\n', '\f'], StringSplitOptions.RemoveEmptyEntries);
        if (words.Length == 0) return "ERR malformed";
        int required = words[0] switch { "entry-check" => 7, "scene-timer" => 2, "scene-write" => 4, _ => 0 };
        if (words[0] == "world-step" || (required != 0 && words.Length != required)) return "ERR malformed";
        if (required != 0)
        {
            uint now = unchecked((uint)start.ElapsedMilliseconds);
            return world.Execute($"{words[0]} {now} {string.Join(' ', words[1..])}");
        }
        string reply = world.WorkerRequest(string.Join(' ', words));
        if (washi && words is ["enter", var player, _, _] && reply.StartsWith("OK ", StringComparison.Ordinal))
        {
            ulong id = ulong.Parse(player, CultureInfo.InvariantCulture);
            ulong generation = ulong.Parse(reply.AsSpan(3), CultureInfo.InvariantCulture);
            world.Timers.EnterWashi(unchecked((uint)start.ElapsedMilliseconds), id, generation);
        }
        return reply;
    }
}
