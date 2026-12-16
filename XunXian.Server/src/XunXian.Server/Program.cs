using System.Globalization;
using System.Text;

namespace Server;

static class Program
{
    static int Main(string[] args)
    {
        CultureInfo.DefaultThreadCurrentCulture = CultureInfo.InvariantCulture;
        try
        {
            if (args is ["gateway", ..]) return GatewayRunner.Run(args[1..]);
            if (args is ["character-store", ..]) return CharacterStoreCommands.Run(args[1..]);
            if (args is ["world-pack", "export", var main, var scenes, var map, var output] && ushort.TryParse(map, out var id))
            {
                var exported = WorldPack.Export(main, scenes, id, output);
                Console.WriteLine($"world pack scene={exported.Scene} members={exported.Members.Length} missing-refresh={exported.MissingRefresh.Length}");
                return 0;
            }
            if (args is ["world-pack", "verify", var pack])
            {
                var verified = WorldPack.Verify(pack);
                Console.WriteLine($"world pack scene={verified.Scene} members={verified.Members.Length} verified");
                return 0;
            }
            if (args is ["scene", ..]) return SceneWorker.Run(args);
            if (args is ["import", var source, var destination])
            {
                Console.WriteLine($"imported={World.ImportLegacy(source, destination)}");
                return 0;
            }
            if (args is ["inspect", "events", var catalog, var time, .. var extra] && extra.Length <= 1)
                return EventInspection.Run(catalog, time, Console.Out, extra.FirstOrDefault());
            if (args is ["inspect", "save", var path]) return SaveInspection.Run(path);
            if (args is ["inspect", "scene71", var tables, var shm])
            {
                Console.WriteLine(System.Text.Json.JsonSerializer.Serialize(Preload71.Inspect(tables, shm)));
                return 0;
            }
            if (args is ["inspect", ..]) return ResourceInspection.Run(args[1..], Console.Out);
            if (args is ["replay", ..]) return Replay.Run(args[1..]);
            if (args is ["initial" or "resume", _]) return Replay.Run(args);
            if (args is ["worker" or "realtime", ..])
                args = args[0] == "worker" ? args[1..] : [.. args[1..], "--realtime"];
            if (args is not ([_, _] or [_, _, "--realtime"]) || !ushort.TryParse(args[1], out var radius) || radius == 0)
                throw new ArgumentException("worker <journal> <positive-radius> [--realtime] | replay initial|resume <journal> | " + ResourceInspection.Usage);
            if (args.Length == 3) return Realtime.Run(args[..2]);
            using var world = new World(args[0], radius);
            using var input = new BufferedStream(Console.OpenStandardInput());
            var utf8 = new UTF8Encoding(false, true);
            var buffer = new byte[1024];
            Console.WriteLine("READY 1");
            int length = 0;
            while (true)
            {
                var b = input.ReadByte();
                if (b < 0 && length == 0) return 0;
                if (b < 0 || length >= buffer.Length) { Console.WriteLine("ERR framing"); return 0; }
                if (b != '\n') { buffer[length++] = (byte)b; continue; }
                try { Console.WriteLine(world.WorkerRequest(utf8.GetString(buffer, 0, length))); }
                catch (DecoderFallbackException) { Console.WriteLine("ERR malformed"); }
                length = 0;
            }
        }
        catch (Exception ex) { Console.Error.WriteLine(ex.Message); return 1; }
    }
}
