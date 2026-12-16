using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Server;

// Loopback line selection for the original client, matching gateway_line.py and line_server.py.
public sealed class LocalLineHost : IDisposable
{
    private sealed class Peer(byte[] key, long now)
    {
        public readonly byte[] Key = key;
        public readonly NativeQuickCrypt Tx = new(key);
        public long Expires = now + 30000;
        public long RebindAt = now + 2000;
        public long TicketAt = long.MaxValue;
        public int Replies;
        public bool Verified;
    }

    private readonly Dictionary<IPEndPoint, Peer> peers = [];
    private readonly UdpClient socket;
    private readonly ushort world;
    private readonly CancellationTokenSource stop = new();
    private readonly Task loop;
    private static int nextId = 65535;
    public int Port { get; }

    public LocalLineHost(int port, int worldPort)
    {
        if (port % 4 != 0 || worldPort is < 1 or > 65535) throw new ArgumentException("Invalid local line ports");
        world = (ushort)worldPort;
        socket = new UdpClient(new IPEndPoint(IPAddress.Loopback, port));
        Port = ((IPEndPoint)socket.Client.LocalEndPoint!).Port;
        loop = Run(stop.Token);
    }

    private void Send(IPEndPoint endpoint, byte[] bytes) => socket.Send(bytes, bytes.Length, endpoint);

    private void Route(IPEndPoint endpoint, Peer peer)
    {
        var ticket = LineProtocol.TicketPlain((uint)Interlocked.Increment(ref nextId), "127.0.0.1", world);
        Send(endpoint, LineProtocol.DataFrame(peer.Tx.Transform(ticket), [0,0], 1));
        peer.TicketAt = long.MaxValue;
        Console.WriteLine($"LINE {Port} routed to {world}");
    }

    private void Receive(IPEndPoint endpoint, byte[] frame, long now)
    {
        var kind = NativeTransport.OpenFrame(frame).Kind;
        if (kind == NativeTransport.FrameHello)
        {
            var client = LineProtocol.ReadLineHello(frame);
            var pair = NativeTransport.GenerateDhKeyPair();
            peers[endpoint] = new Peer(NativeTransport.DeriveSharedKey(pair.PrivateKey, client), now);
            Send(endpoint, LineProtocol.ExchangeReply(pair.Public128));
            Console.WriteLine($"LINE {Port} hello");
            return;
        }
        peers.TryGetValue(endpoint, out var peer);
        if (kind == NativeTransport.FrameProof)
        {
            // The client may change its UDP port. Only move a pending entry after proof verification.
            var previous = endpoint;
            if (peer == null)
            {
                var waiting = peers.Where(p => !p.Value.Verified && p.Value.RebindAt == long.MaxValue && p.Key.Address.Equals(endpoint.Address)).Take(2).ToArray();
                if (waiting.Length != 1) return;
                (previous,peer) = (waiting[0].Key,waiting[0].Value);
            }
            if (peer.Verified) return;
            var ack = LineProtocol.ConfirmLineProof(frame,peer.Key);
            peers.Remove(previous);
            peers[endpoint] = peer;
            peer.Verified = true;
            peer.TicketAt = now + 1000;
            Send(endpoint,ack);
            Send(endpoint,LineProtocol.DataFrame(peer.Tx.Transform(LineProtocol.V30Probe),[0,0],0));
            Console.WriteLine($"LINE {Port} confirmed");
            return;
        }
        if (peer == null) return;
        switch (kind)
        {
            case 7:
                Send(endpoint,LineProtocol.HeartbeatEcho(frame));
                Send(endpoint,LineProtocol.HeartbeatProbe(frame));
                break;
            case 0 when !peer.Verified && ++peer.Replies == 3 && peer.RebindAt != long.MaxValue:
                peer.RebindAt = now;
                break;
            case 4: Send(endpoint,LineProtocol.Type4Reply()); break;
            case 6 when peer.Verified:
                Send(endpoint,LineProtocol.DataAck(frame));
                if (peer.TicketAt != long.MaxValue) Route(endpoint,peer);
                break;
        }
    }

    private async Task Run(CancellationToken ct)
    {
        using var timer = new PeriodicTimer(TimeSpan.FromMilliseconds(40));
        try
        {
            var receive = socket.ReceiveAsync(ct).AsTask();
            var tick = timer.WaitForNextTickAsync(ct).AsTask();
            while (!ct.IsCancellationRequested)
            {
                await Task.WhenAny(receive,tick);
                var now = Environment.TickCount64;
                if (receive.IsCompleted)
                {
                    try
                    {
                        var data = await receive;
                        Receive(data.RemoteEndPoint,data.Buffer,now);
                    }
                    catch (Exception e) when (e is WireException or ArgumentException or SocketException)
                    { Console.Error.WriteLine($"LINE {Port} rejected: {e.Message}"); }
                    receive = socket.ReceiveAsync(ct).AsTask();
                }
                if (!tick.IsCompleted) continue;
                if (!await tick) break;
                tick = timer.WaitForNextTickAsync(ct).AsTask();
                foreach (var (endpoint,peer) in peers.ToArray())
                {
                    if (now >= peer.Expires) { peers.Remove(endpoint); continue; }
                    try
                    {
                        if (!peer.Verified && now >= peer.RebindAt)
                        {
                            Send(endpoint,LineProtocol.RebindFrame());
                            peer.RebindAt = long.MaxValue;
                        }
                        if (peer.Verified && now >= peer.TicketAt) Route(endpoint,peer);
                    }
                    catch (SocketException) { peers.Remove(endpoint); }
                }
            }
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { }
    }

    public void Dispose()
    {
        stop.Cancel();
        try { loop.GetAwaiter().GetResult(); }
        finally { socket.Dispose(); stop.Dispose(); }
    }
}
