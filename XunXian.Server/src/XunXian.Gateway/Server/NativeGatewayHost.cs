using XunXian.Protocol;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using global::Server;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Server;

public sealed class NativeGatewayHost : IAsyncDisposable
{
    private readonly string hostAddress;
    private readonly int requestedPort;
    private readonly OnlineGame game;
    private readonly Dictionary<IPEndPoint, GatewayPeerSession> sessionsByEndpoint = [];
    private readonly Dictionary<OnlinePlayer, GatewayPeerSession> sessionsByPlayer = [];
    private readonly CancellationTokenSource cts = new();
    private UdpClient? udp;
    private Task? receiveTask;
    private Task? maintenanceTask;
    private Task? worldTask;
    private int nextSlot = 1;

    public NativeGatewayServer Server { get; }
    public uint NoopIntervalMs { get; init; } = 5000;
    public uint DropTimeoutMs { get; init; } = 30000;
    public LineTickets? Tickets { get; init; }
    public uint AddressWindowMs { get; init; } = 30000;
    public double SightRadius { get; init; } = 60.0;
    public int BoundPort { get; private set; }

    public NativeGatewayHost(
        NativeGatewayServer server,
        string host = "127.0.0.1",
        int port = 0)
    {
        Server = server;
        game = server.Handlers.Game;
        hostAddress = host;
        requestedPort = port;
    }

    public void Start()
    {
        if (udp != null) return;
        var bindEp = new IPEndPoint(IPAddress.Parse(hostAddress), requestedPort);
        var socket = new UdpClient(bindEp);
        try { worldTask = game.RunAsync(SightRadius, QueueWorldDeliveriesLocked, SendWorldBatchAsync, cts.Token); }
        catch
        {
            socket.Dispose();
            throw;
        }
        udp = socket;
        BoundPort = ((IPEndPoint)socket.Client.LocalEndPoint!).Port;
        receiveTask = Task.Run(() => ReceiveLoopAsync(cts.Token));
        maintenanceTask = Task.Run(() => MaintenanceLoopAsync(cts.Token));
    }

    private async Task ReceiveLoopAsync(CancellationToken ct)
    {
        if (udp is not { } socket) return;
        while (!ct.IsCancellationRequested)
        {
            try
            {
                var result = await socket.ReceiveAsync(ct);
                var replies = ProcessDatagram(result.RemoteEndPoint, result.Buffer);
                await SendBatchAsync(socket, replies, ct);
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (SocketException) when (ct.IsCancellationRequested)
            {
                break;
            }
            catch (SocketException error) when (OperatingSystem.IsWindows() && error.SocketErrorCode == SocketError.ConnectionReset)
            {
                // Windows reports an unreachable UDP peer on the next receive.
                continue;
            }
            catch (Exception error) when (error is WireException or InvalidDataException or FileNotFoundException or DirectoryNotFoundException)
            {
                Console.Error.WriteLine($"GATEWAY rejected packet: {error.Message}");
            }
            catch (Exception error)
            {
                Console.Error.WriteLine($"{DateTimeOffset.Now:O} GATEWAY receive loop failed: {error}");
                throw;
            }
        }
    }

    private async Task MaintenanceLoopAsync(CancellationToken ct)
    {
        const int resendIntervalMs = 200;
        while (!ct.IsCancellationRequested)
        {
            try
            {
                await Task.Delay(resendIntervalMs, ct);
                if (udp == null) continue;
                var toSend = new List<(IPEndPoint Endpoint, byte[] Datagram)>();
                long nowMs = Environment.TickCount64;
                lock (game.SyncRoot)
                {
                    foreach (var kv in sessionsByEndpoint.ToArray())
                    {
                        var session = kv.Value;
                        if (nowMs - session.LastActivityMs > DropTimeoutMs)
                        {
                            EnqueueDeliveries(RemovePeerLocked(kv.Key, session, preserve: true), toSend);
                            continue;
                        }
                        if (session.HandshakeState != PeerHandshakeState.Established) continue;
                        foreach (var (_, dg) in session.SendChannel0.UnackedDatagrams())
                            toSend.Add((kv.Key, dg));
                        foreach (var (_, dg) in session.SendChannel1.UnackedDatagrams())
                            toSend.Add((kv.Key, dg));
                    }
                }
                if (udp is { } socket) await SendBatchAsync(socket, toSend, ct);
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"MAINTENANCE LOOP ERROR: {ex}");
            }
        }
    }

    private static async Task SendBatchAsync(UdpClient socket,
        IReadOnlyList<(IPEndPoint Endpoint, byte[] Datagram)> batch, CancellationToken ct)
    {
        var unavailable = new HashSet<IPEndPoint>();
        foreach (var (endpoint, datagram) in batch)
        {
            if (unavailable.Contains(endpoint)) continue;
            try { await socket.SendAsync(datagram, endpoint, ct); }
            catch (SocketException error) when (!ct.IsCancellationRequested)
            {
                unavailable.Add(endpoint);
                Console.Error.WriteLine($"GATEWAY send failed for {endpoint}: {error.SocketErrorCode}");
            }
        }
    }

    public IReadOnlyList<(IPEndPoint Endpoint, byte[] Datagram)> ProcessDatagram(IPEndPoint remote, ReadOnlySpan<byte> raw)
    {
        if (raw.Length < 4) return [];
        var header = NativeTransport.OpenFrame(raw);
        var (kind, _, channel) = header;

        if (kind == NativeTransport.FrameHello)
        {
            long helloTimeMs = Environment.TickCount64;
            var hello = NativeTransport.DecodeHello(raw);
            byte? line = null;
            if (Tickets != null && !Tickets.TryUse(hello.ClientId, hello.RoutePassword, remote.Address, helloTimeMs, out line) &&
                hello.OriginalClient)
                return [(remote, NativeTransport.EncodeClose(0, 2))];

            var (sPriv, sPub) = NativeTransport.GenerateDhKeyPair();
            var shared = NativeTransport.DeriveSharedKey(sPriv, hello.ClientPub128);
            var helloReplies = new List<(IPEndPoint, byte[])>();
            lock (game.SyncRoot)
            {
                if (sessionsByEndpoint.TryGetValue(remote, out var previous))
                    EnqueueDeliveries(RemovePeerLocked(remote, previous, preserve: true), helloReplies);
                if (Server.Sessions.Count >= 8191) return helloReplies;
                while (Server.Sessions.ContainsKey(nextSlot)) nextSlot = nextSlot % 8191 + 1;
                int assignedSlot = nextSlot;
                nextSlot = nextSlot % 8191 + 1;
                var session = new GatewayPeerSession(assignedSlot)
                {
                    ClientId = (int)hello.ClientId,
                    RemoteEndPoint = remote,
                    HandshakeState = PeerHandshakeState.AwaitProof,
                    SharedKey = shared,
                    OriginalClient = hello.OriginalClient,
                    RecvCrypt0 = new NativeQuickCrypt(shared),
                    RecvCrypt1 = new NativeQuickCrypt(shared),
                    SendCrypt0 = new NativeQuickCrypt(shared),
                    SendCrypt1 = new NativeQuickCrypt(shared),
                    LastActivityMs = Environment.TickCount64,
                    RoutedLine = line,
                };
                sessionsByEndpoint[remote] = session;
                Server.Sessions[assignedSlot] = session;
                sessionsByPlayer[session.Player] = session;

                helloReplies.Add((remote, NativeTransport.EncodeChallenge(
                    sPub,
                    (ushort)assignedSlot,
                    NoopIntervalMs,
                    DropTimeoutMs,
                    AddressWindowMs)));
            }
            return helloReplies;
        }

        var outbound = new List<(IPEndPoint, byte[])>();
        lock (game.SyncRoot)
        {
            long nowMs = Environment.TickCount64;
            if (!sessionsByEndpoint.TryGetValue(remote, out var peer))
            {
                return outbound;
            }
            peer.LastActivityMs = nowMs;

            if (kind == NativeTransport.FrameProof)
            {
                if (peer.SharedKey == null) return outbound;
                var proof = NativeTransport.VerifyProof(raw, peer.SharedKey);
                peer.RecvCrypt0 ??= new NativeQuickCrypt(peer.SharedKey);
                peer.RecvCrypt1 ??= new NativeQuickCrypt(peer.SharedKey);
                peer.SendCrypt0 ??= new NativeQuickCrypt(peer.SharedKey);
                peer.SendCrypt1 ??= new NativeQuickCrypt(peer.SharedKey);
                peer.HandshakeState = PeerHandshakeState.Established;
                outbound.Add((remote, NativeTransport.EncodeProofAck(proof.Counter, 0)));
                return outbound;
            }

            if (peer.HandshakeState == PeerHandshakeState.AwaitProof &&
                peer.OriginalClient &&
                kind == NativeTransport.FrameData &&
                channel == 0)
            {
                var firstMessages = peer.Channel0.Feed(NativeTransport.DecodeData(header, raw), s => peer.RecvCrypt0!.Transform(s, decrypt: true));
                if (firstMessages.Count == 0)
                {
                    return outbound;
                }

                GmsLoginRequest login;
                try
                {
                    login = NativeAppCodecs.DecodeClientRequest(0, firstMessages[0], peer.GzsIndex, false)
                        as GmsLoginRequest ?? throw new WireException("expected initial login");
                }
                catch (WireException)
                {
                    outbound.Add((remote, NativeTransport.EncodeClose(0, 2)));
                    DisconnectPeerLocked(remote, peer, outbound);
                    return outbound;
                }

                peer.HandshakeState = PeerHandshakeState.Established;
                outbound.Add((remote, NativeTransportChannels.EncodeAck5(0, new Dictionary<int, SafeAck>
                {
                    [0] = peer.Channel0.BuildAck()
                })));

                var previousPlayer = peer.Player;
                var deliveries = Server.Handlers.Dispatch(peer, login, Server.Sessions.Values, SightRadius);
                RebindPlayerLocked(peer, previousPlayer);
                EnqueueDeliveries(deliveries, outbound);
                DispatchMessages(peer, 0, firstMessages.Skip(1), outbound);
                return outbound;
            }

            if (peer.HandshakeState != PeerHandshakeState.Established)
            {
                return outbound;
            }

            if (kind == NativeTransport.FrameNoop)
            {
                var noop = NativeTransportChannels.DecodeNoop(raw, peer.PeerSlot);
                uint u32Now = unchecked((uint)nowMs);
                peer.RttMs = NativeTransportChannels.UpdateRtt(peer.RttMs, u32Now, noop);
                var reply = NativeTransportChannels.BuildNoopReply(noop, 0, u32Now);
                if (reply != null) outbound.Add((remote, reply));
                return outbound;
            }

            if (kind == NativeTransport.FrameAck5)
            {
                var (_, acks) = NativeTransportChannels.DecodeAck5(raw);
                if (acks.TryGetValue(0, out var a0)) peer.SendChannel0.ApplyAck(a0);
                if (acks.TryGetValue(1, out var a1)) peer.SendChannel1.ApplyAck(a1);
                return outbound;
            }

            if (kind == NativeTransport.FrameClose)
            {
                if (header.PeerSlot != peer.PeerSlot) return outbound;
                DisconnectPeerLocked(remote, peer, outbound);
                return outbound;
            }

            if (kind == NativeTransport.FrameData)
            {
                var frame = channel <= 3 ? NativeTransport.DecodeData(header, raw) : default;
                IReadOnlyList<byte[]> messages = channel switch
                {
                    0 => peer.Channel0.Feed(frame, s => peer.RecvCrypt0!.Transform(s, decrypt: true)),
                    1 => peer.Channel1.Feed(frame, s => peer.RecvCrypt1!.Transform(s, decrypt: true)),
                    2 => peer.Channel2.Feed(frame),
                    3 => peer.Channel3.Feed(frame),
                    _ => []
                };

                var ackChannels = new Dictionary<int, SafeAck>();
                if (peer.Channel0.AckNeeded) ackChannels[0] = peer.Channel0.BuildAck();
                if (peer.Channel1.AckNeeded) ackChannels[1] = peer.Channel1.BuildAck();
                if (ackChannels.Count > 0)
                {
                    outbound.Add((remote, NativeTransportChannels.EncodeAck5(0, ackChannels)));
                }

                DispatchMessages(peer, channel, messages, outbound);
            }
        }
        return outbound;
    }

    private void DispatchMessages(GatewayPeerSession peer, int channel, IEnumerable<byte[]> messages,
        List<(IPEndPoint, byte[])> outbound)
    {
        foreach (var message in messages)
        {
            if (peer.HandshakeState != PeerHandshakeState.Established) return;
            try
            {
                var previousPlayer = peer.Player;
                var deliveries = Server.Handlers.DispatchChannel(peer, channel, message, Server.Sessions.Values, SightRadius);
                RebindPlayerLocked(peer, previousPlayer);
                EnqueueDeliveries(deliveries, outbound);
                List<GatewayPeerSession>? replaced = null;
                foreach (var session in Server.Sessions.Values)
                    if (session.Replaced && session.RemoteEndPoint != null)
                        (replaced ??= []).Add(session);
                if (replaced == null) continue;
                foreach (var superseded in replaced)
                {
                    var endpoint = superseded.RemoteEndPoint!;
                    outbound.RemoveAll(item => item.Item1.Equals(endpoint));
                    outbound.Add((endpoint, NativeTransport.EncodeClose(0, 2)));
                    RemovePeerLocked(endpoint, superseded);
                }
            }
            catch (WireException error)
            {
                Console.Error.WriteLine($"GATEWAY rejected request for slot {peer.PeerSlot}: {error.Message}");
            }
        }
    }

    private void EnqueueDeliveries(IReadOnlyList<OutboundDelivery> deliveries, List<(IPEndPoint, byte[])> outbound)
    {
        if (deliveries.Count == 0) return;
        var pending = new Queue<IReadOnlyList<OutboundDelivery>>();
        pending.Enqueue(deliveries);
        while (pending.TryDequeue(out var batch))
        foreach (var d in batch)
        {
            var crypt = d.Channel == 1 ? d.Target.SendCrypt1 : d.Target.SendCrypt0;
            if (d.Target.HandshakeState != PeerHandshakeState.Established ||
                d.Target.RemoteEndPoint is not { } endpoint || crypt == null) continue;
            var payload = NativeAppCodecs.EncodeForClient(d.Message, d.Channel, d.Target.OriginalClient);
            var sender = d.Channel == 1 ? d.Target.SendChannel1 : d.Target.SendChannel0;
            try
            {
                foreach (var dg in sender.Queue(payload, s => crypt.Transform(s, decrypt: false)))
                    outbound.Add((endpoint, dg));
            }
            catch (SafeSendWindowFullException)
            {
                Console.Error.WriteLine($"GATEWAY send window full for slot {d.Target.PeerSlot}, channel {d.Channel}");
                outbound.RemoveAll(item => item.Item1.Equals(endpoint));
                outbound.Add((endpoint, NativeTransport.EncodeClose(0, 2)));
                pending.Enqueue(RemovePeerLocked(endpoint, d.Target, preserve: true));
            }
        }
    }

    private void DisconnectPeerLocked(IPEndPoint remote, GatewayPeerSession peer, List<(IPEndPoint, byte[])> outbound)
        => EnqueueDeliveries(RemovePeerLocked(remote, peer), outbound);

    private void RebindPlayerLocked(GatewayPeerSession peer, OnlinePlayer previousPlayer)
    {
        if (ReferenceEquals(peer.Player, previousPlayer)) return;
        RemovePlayerMappingLocked(previousPlayer, peer);
        sessionsByPlayer[peer.Player] = peer;
    }

    private void RemovePlayerMappingLocked(OnlinePlayer player, GatewayPeerSession peer)
    {
        if (sessionsByPlayer.TryGetValue(player, out var mapped) && ReferenceEquals(mapped, peer))
            sessionsByPlayer.Remove(player);
    }

    private IReadOnlyList<OutboundDelivery> RemovePeerLocked(IPEndPoint remote, GatewayPeerSession peer, bool preserve = false)
    {
        if (!sessionsByEndpoint.TryGetValue(remote, out var current) || current != peer) return [];
        peer.HandshakeState = PeerHandshakeState.Closed;
        sessionsByEndpoint.Remove(remote);
        Server.Sessions.Remove(peer.PeerSlot);
        RemovePlayerMappingLocked(peer.Player, peer);
        return GatewayPacketHandlers.Deliver(game.Disconnect(peer.Player, peer.WorldEpoch, interrupted: preserve),
            sessionsByPlayer);
    }

    private List<(IPEndPoint Endpoint, byte[] Datagram)> QueueWorldDeliveriesLocked(IReadOnlyList<WorldDelivery> results)
    {
        var outbound = new List<(IPEndPoint Endpoint, byte[] Datagram)>();
        var deliveries = GatewayPacketHandlers.Deliver(results, sessionsByPlayer);
        GatewayPacketHandlers.ApplyExitTransitions(deliveries);
        EnqueueDeliveries(deliveries, outbound);
        return outbound;
    }

    private async Task SendWorldBatchAsync(List<(IPEndPoint Endpoint, byte[] Datagram)> outbound, CancellationToken ct)
    {
        if (udp is { } socket && outbound.Count > 0) await SendBatchAsync(socket, outbound, ct);
    }

    public async Task StopAsync()
    {
        cts.Cancel();
        if (receiveTask != null)
        {
            try { await receiveTask; } catch { }
        }
        if (maintenanceTask != null)
        {
            try { await maintenanceTask; } catch (OperationCanceledException) { }
        }
        if (worldTask != null) await worldTask;
        udp?.Dispose();
        udp = null;
        lock (game.SyncRoot)
        {
            foreach (var (address, peer) in sessionsByEndpoint.ToArray())
                DisconnectPeerLocked(address, peer, []);
            game.Shutdown();
        }
    }

    public async ValueTask DisposeAsync()
    {
        await StopAsync();
        cts.Dispose();
    }
}
