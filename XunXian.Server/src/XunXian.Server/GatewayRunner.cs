using XunXian.Gateway.Server;
using XunXian.Resources.Mount;
using XunXian.Resources.World;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

public sealed record GatewayOptions(
    string Host,
    int Port,
    string? SaveDir,
    string? WorldRoot,
    double SightRadius,
    bool ShowHelp);

public static class GatewayRunner
{
    public const string Usage =
        "gateway [--host 127.0.0.1] [--port 7000] [--saves <dir>] [--world <dir>] [--sight-radius 60]";

    public static GatewayOptions ParseOptions(string[] args)
    {
        string host = "127.0.0.1";
        int port = 7000;
        string? saveDir = null;
        string? worldRoot = null;
        double sightRadius = 60.0;
        bool showHelp = false;

        for (int i = 0; i < args.Length; i++)
        {
            switch (args[i])
            {
                case "--help" or "-h":
                    showHelp = true;
                    break;
                case "--host" when i + 1 < args.Length:
                    host = args[++i];
                    break;
                case "--port" when i + 1 < args.Length:
                    if (!int.TryParse(args[++i], out port) || port is < 0 or > 65535)
                        throw new ArgumentException("invalid --port");
                    break;
                case "--saves" when i + 1 < args.Length:
                    saveDir = args[++i];
                    break;
                case "--world" when i + 1 < args.Length:
                    worldRoot = args[++i];
                    break;
                case "--sight-radius" when i + 1 < args.Length:
                    if (!double.TryParse(args[++i], out sightRadius) || !double.IsFinite(sightRadius) || sightRadius <= 0)
                        throw new ArgumentException("invalid --sight-radius");
                    break;
                default:
                    throw new ArgumentException($"unknown gateway option: {args[i]} | {Usage}");
            }
        }
        return new GatewayOptions(host, port, saveDir, worldRoot, sightRadius, showHelp);
    }

    public static int Run(string[] args)
    {
        var opts = ParseOptions(args);
        if (opts.ShowHelp)
        {
            Console.WriteLine(Usage);
            return 0;
        }

        WorldResources? resources = null;
        ResidentSceneService? sceneService = null;
        GameplayRuntime? gameplay = null;
        if (!string.IsNullOrWhiteSpace(opts.WorldRoot))
        {
            resources = new WorldResources(opts.WorldRoot, ["mb", "dynamicmb", "script"]);
            var snapshot = WorldResourceSnapshot.Load(resources);
            sceneService = new ResidentSceneService(snapshot);
            gameplay = new GameplayRuntime(sceneService);
        }

        SavedScene? savedScene = null;
        try
        {
            var plane = new OfflineControlPlane(opts.SaveDir);
            if (!string.IsNullOrWhiteSpace(opts.SaveDir))
            {
                var template = new SceneTemplate(1, 1, (ushort)Math.Clamp(opts.SightRadius, 1, 65535));
                savedScene = sceneService != null
                    ? sceneService.GetOrCreateSavedScene(Path.Combine(opts.SaveDir, "scene"), template, 1)
                    : new SavedScene(Path.Combine(opts.SaveDir, "scene"), template, 1);
            }
            var server = new NativeGatewayServer(plane, savedScene, gameplay?.Skills);
            using var stopSignal = new ManualResetEventSlim(false);
            Console.CancelKeyPress += (_, e) =>
            {
                e.Cancel = true;
                stopSignal.Set();
            };

            using var hostWrapper = RunHostBlocking(server, gameplay, opts, stopSignal);
            return 0;
        }
        finally
        {
            if (sceneService != null) sceneService.Dispose();
            else savedScene?.Dispose();
            resources?.Dispose();
        }
    }

    private static IDisposable RunHostBlocking(
        NativeGatewayServer server,
        GameplayRuntime? gameplay,
        GatewayOptions opts,
        ManualResetEventSlim stopSignal)
    {
        var host = new NativeGatewayHost(server, gameplay, opts.Host, opts.Port)
        {
            SightRadius = opts.SightRadius,
        };
        host.Start();
        Console.WriteLine($"GATEWAY READY {opts.Host}:{host.BoundPort}");
        stopSignal.Wait();
        host.StopAsync().GetAwaiter().GetResult();
        return new AsyncDisposableAdapter(host);
    }

    private sealed class AsyncDisposableAdapter(IAsyncDisposable inner) : IDisposable
    {
        public void Dispose() => inner.DisposeAsync().AsTask().GetAwaiter().GetResult();
    }
}
