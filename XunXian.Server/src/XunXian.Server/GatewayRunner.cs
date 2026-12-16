using XunXian.Gateway.Server;

namespace Server;

public static partial class GatewayRunner
{
    public static int Run(string[] args)
    {
        var opts = ParseOptions(args);
        if (opts.ShowHelp)
        {
            Console.WriteLine(Usage);
            return 0;
        }

        using var app = new GatewayApplication(opts);
        using var stop = new ManualResetEventSlim();
        void Cancel(object? sender, ConsoleCancelEventArgs e)
        {
            e.Cancel = true;
            stop.Set();
        }

        var configured = app.Server.Handlers.Game.Lines?.All.Where(l => l.EntryPort != null)
            .ToDictionary(l => l.EntryPort!.Value, l => (byte?)l.WireIndex) ?? [];
        foreach (int port in opts.LinePorts ?? []) configured.TryAdd(port, null);
        if (configured.Count != 0 && (opts.Host != "127.0.0.1" || configured.ContainsKey(opts.Port)))
            throw new ArgumentException("line entry requires a separate loopback gateway");
        var tickets = configured.Count != 0 ? new LineTickets() : null;
        var host = new NativeGatewayHost(app.Server, app.Gameplay, opts.Host, opts.Port)
        {
            SightRadius = opts.SightRadius,
            Tickets = tickets,
            DisconnectRetentionSeconds = opts.ReconnectSeconds
        };
        var lines = new List<LocalLineHost>();
        Console.CancelKeyPress += Cancel;
        try
        {
            host.Start();
            foreach (var (port, line) in configured) lines.Add(new LocalLineHost(port, host.BoundPort, tickets, line));
            foreach (var line in lines) Console.WriteLine($"LINE READY 127.0.0.1:{line.Port}");
            Console.WriteLine($"GATEWAY READY {opts.Host}:{host.BoundPort}");
            stop.Wait();
            return 0;
        }
        finally
        {
            Console.CancelKeyPress -= Cancel;
            foreach (var line in lines) line.Dispose();
            host.DisposeAsync().AsTask().GetAwaiter().GetResult();
        }
    }
}
