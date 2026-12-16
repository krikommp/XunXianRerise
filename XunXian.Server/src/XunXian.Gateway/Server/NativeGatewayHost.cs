using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Runtime.Scenes;

namespace XunXian.Gateway.Server;

public sealed class NativeGatewayHost : IAsyncDisposable
{
    private readonly string hostAddress;
    private readonly int requestedPort;
    private readonly object gate = new();
    private readonly Dictionary<IPEndPoint, GatewayPeerSession> sessionsByEndpoint = [];
    private readonly CancellationTokenSource cts = new();
    private UdpClient? udp;
    private Task? receiveTask;
    private Task? maintenanceTask;
    private int nextSlot = 1;

    public NativeGatewayServer Server { get; }
    public GameplayRuntime? Gameplay { get; }
    public uint NoopIntervalMs { get; init; } = 5000;
    public uint DropTimeoutMs { get; init; } = 30000;
    public uint AddressWindowMs { get; init; } = 30000;
    public double SightRadius { get; init; } = 60.0;
    public int BoundPort { get; private set; }

    public NativeGatewayHost(
        NativeGatewayServer? server = null,
        GameplayRuntime? gameplay = null,
        string host = "127.0.0.1",
        int port = 0)
    {
        Server = server ?? new NativeGatewayServer();
        Gameplay = gameplay;
        hostAddress = host;
        requestedPort = port;
    }

    public void Start()
    {
        if (udp != null) return;
        var bindEp = new IPEndPoint(IPAddress.Parse(hostAddress), requestedPort);
        udp = new UdpClient(bindEp);
        BoundPort = ((IPEndPoint)udp.Client.LocalEndPoint!).Port;
        receiveTask = Task.Run(() => ReceiveLoopAsync(cts.Token));
        maintenanceTask = Task.Run(() => MaintenanceLoopAsync(cts.Token));
    }

    private async Task ReceiveLoopAsync(CancellationToken ct)
    {
        if (udp == null) return;
        while (!ct.IsCancellationRequested)
        {
            try
            {
                var result = await udp.ReceiveAsync(ct);
                var replies = ProcessDatagram(result.RemoteEndPoint, result.Buffer);
                foreach (var (ep, datagram) in replies)
                {
                    await udp.SendAsync(datagram, ep, ct);
                }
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
        long nextResend = Environment.TickCount64 + resendIntervalMs;
        while (!ct.IsCancellationRequested)
        {
            try
            {
                await Task.Delay((int)global::Server.WorldClock.StepMs, ct);
                if (udp == null) continue;
                var toSend = new List<(IPEndPoint Endpoint, byte[] Datagram)>();
                long nowMs = Environment.TickCount64;
                lock (gate)
                {
                    if (Gameplay != null)
                    {
                        Gameplay.Tick(nowMs / 1000.0);
                        var notices = Gameplay.DrainNotices();
                        if (notices.Count > 0)
                        {
                            var noticeDeliveries = new List<OutboundDelivery>();
                            foreach (var notice in notices)
                            {
                                var pkt = GatewayWorldEntry.EncodeSceneText(notice.EventId);
                                foreach (var peer in Server.Sessions.Values)
                                {
                                    if (peer.InWorld && peer.HandshakeState == PeerHandshakeState.Established)
                                    {
                                        noticeDeliveries.Add(new OutboundDelivery(peer, 0, pkt));
                                    }
                                }
                            }
                            EnqueueDeliveries(noticeDeliveries, toSend);
                        }
                    }
                    var combatDeliveries = Server.Handlers.Tick(
                        Server.Sessions.Values.ToArray(),
                        nowMs / 1000.0, SightRadius);
                    EnqueueDeliveries(combatDeliveries, toSend);
                    if (nowMs >= nextResend)
                    {
                        nextResend = nowMs + resendIntervalMs;
                        foreach (var kv in sessionsByEndpoint.ToArray())
                        {
                            var session = kv.Value;
                            if (session.HandshakeState != PeerHandshakeState.Established) continue;
                            foreach (var (_, dg) in session.SendChannel0.UnackedDatagrams())
                                toSend.Add((kv.Key, dg));
                            foreach (var (_, dg) in session.SendChannel1.UnackedDatagrams())
                                toSend.Add((kv.Key, dg));
                            if (nowMs - session.LastActivityMs > DropTimeoutMs)
                                DisconnectPeerLocked(kv.Key, session, toSend);
                        }
                    }
                }
                foreach (var (ep, dg) in toSend)
                {
                    await udp.SendAsync(dg, ep, ct);
                }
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

    public IReadOnlyList<(IPEndPoint Endpoint, byte[] Datagram)> ProcessDatagram(IPEndPoint remote, ReadOnlySpan<byte> raw)
    {
        var outbound = new List<(IPEndPoint, byte[])>();
        if (raw.Length < 4) return outbound;

        lock (gate)
        {
            long nowMs = Environment.TickCount64;
            var (kind, slot, channel) = NativeTransport.OpenFrame(raw);

            if (kind == NativeTransport.FrameHello)
            {
                var hello = NativeTransport.DecodeHello(raw);
                if (sessionsByEndpoint.TryGetValue(remote, out var previous))
                    DisconnectPeerLocked(remote, previous, outbound);
                if (Server.Sessions.Count >= 8191) return outbound;
                while (Server.Sessions.ContainsKey(nextSlot)) nextSlot = nextSlot % 8191 + 1;
                int assignedSlot = nextSlot;
                nextSlot = nextSlot % 8191 + 1;
                var (sPriv, sPub) = NativeTransport.GenerateDhKeyPair();
                var shared = NativeTransport.DeriveSharedKey(sPriv, hello.ClientPub128);

                var session = new GatewayPeerSession(assignedSlot)
                {
                    ClientId = (int)hello.ClientId,
                    RemoteEndPoint = remote,
                    HandshakeState = PeerHandshakeState.AwaitProof,
                    ServerDhPrivate = sPriv,
                    SharedKey = shared,
                    OriginalClient = raw[1] == 0x81,
                    RecvCrypt0 = new NativeQuickCrypt(shared),
                    RecvCrypt1 = new NativeQuickCrypt(shared),
                    SendCrypt0 = new NativeQuickCrypt(shared),
                    SendCrypt1 = new NativeQuickCrypt(shared),
                    LastActivityMs = nowMs,
                };
                sessionsByEndpoint[remote] = session;
                Server.Sessions[assignedSlot] = session;

                outbound.Add((remote, NativeTransport.EncodeChallenge(
                    sPub,
                    (ushort)assignedSlot,
                    NoopIntervalMs,
                    DropTimeoutMs,
                    AddressWindowMs)));
                return outbound;
            }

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
                var firstMessages = peer.Channel0.Feed(raw, s => peer.RecvCrypt0!.Transform(s, decrypt: true));
                if (firstMessages.Count == 0)
                {
                    return outbound;
                }

                try
                {
                    var (_, routeIdx, body) = NativeAppCodecs.UnwrapClientRoute(firstMessages[0]);
                    if (routeIdx != NativeAppCodecs.RouteGms || body.Length == 0 || body[0] != 0x03)
                    {
                        outbound.Add((remote, NativeTransport.EncodeClose(0, 2)));
                        DisconnectPeerLocked(remote, peer, outbound);
                        return outbound;
                    }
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

                var peersSnapshot = Server.Sessions.Values.ToArray();
                foreach (var msg in firstMessages)
                {
                    var deliveries = Server.Handlers.DispatchChannel(peer, 0, msg, peersSnapshot, SightRadius);
                    EnqueueDeliveries(deliveries, outbound);
                }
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
                var reply = NativeTransportChannels.BuildNoopReply(noop, peer.PeerSlot, u32Now);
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
                DisconnectPeerLocked(remote, peer, outbound);
                return outbound;
            }

            if (kind == NativeTransport.FrameData)
            {
                IReadOnlyList<byte[]> messages = channel switch
                {
                    0 => peer.Channel0.Feed(raw, s => peer.RecvCrypt0!.Transform(s, decrypt: true)),
                    1 => peer.Channel1.Feed(raw, s => peer.RecvCrypt1!.Transform(s, decrypt: true)),
                    2 => peer.Channel2.Feed(raw),
                    3 => peer.Channel3.Feed(raw),
                    _ => []
                };

                var ackChannels = new Dictionary<int, SafeAck>();
                if (peer.Channel0.AckNeeded) ackChannels[0] = peer.Channel0.BuildAck();
                if (peer.Channel1.AckNeeded) ackChannels[1] = peer.Channel1.BuildAck();
                if (ackChannels.Count > 0)
                {
                    outbound.Add((remote, NativeTransportChannels.EncodeAck5(0, ackChannels)));
                }

                var allPeers = Server.Sessions.Values.ToArray();
                foreach (var msg in messages)
                {
                    var deliveries = Server.Handlers.DispatchChannel(peer, channel, msg, allPeers, SightRadius);
                    EnqueueDeliveries(deliveries, outbound);
                }
            }
        }
        return outbound;
    }

    private void EnqueueDeliveries(IReadOnlyList<OutboundDelivery> deliveries, List<(IPEndPoint, byte[])> outbound)
    {
        foreach (var d in deliveries)
        {
            var crypt = d.Channel == 1 ? d.Target.SendCrypt1 : d.Target.SendCrypt0;
            if (d.Target.RemoteEndPoint == null || crypt == null) continue;
            var payload = d.Payload;
            if (d.Target.OriginalClient && d.Channel == 0 && payload.Length >= 2 && payload[0] == 0x71)
            {
                var rewritten = new byte[payload.Length];
                payload.CopyTo(rewritten, 0);
                rewritten[0] = 0x70;
                payload = rewritten;
            }
            var sender = d.Channel == 1 ? d.Target.SendChannel1 : d.Target.SendChannel0;
            var datagrams = sender.Queue(payload, s => crypt.Transform(s, decrypt: false));
            foreach (var dg in datagrams)
            {
                outbound.Add((d.Target.RemoteEndPoint, dg));
            }
        }
    }

    private void DisconnectPeerLocked(IPEndPoint remote, GatewayPeerSession peer, List<(IPEndPoint, byte[])> outbound)
    {
        if (peer.InWorld)
        {
            try { Server.Handlers.Lobby.PersistSessionSave(peer); }
            catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException)
            {
                peer.Detach();
                Console.Error.WriteLine($"Disconnect save failed for slot {peer.PeerSlot}: {error.Message}");
            }
            var deliveries = new List<OutboundDelivery>();
            Server.Handlers.Lobby.LeaveWorld(peer, Server.Sessions.Values.ToArray(), deliveries);
            EnqueueDeliveries(deliveries, outbound);
        }
        peer.HandshakeState = PeerHandshakeState.Closed;
        sessionsByEndpoint.Remove(remote);
        Server.DisconnectSession(peer.PeerSlot);
    }

    public async Task StopAsync()
    {
        cts.Cancel();
        udp?.Dispose();
        udp = null;
        if (receiveTask != null)
        {
            try { await receiveTask; } catch { }
        }
        if (maintenanceTask != null)
        {
            try { await maintenanceTask; } catch (OperationCanceledException) { }
        }
        foreach (var (address, peer) in sessionsByEndpoint.ToArray())
        {
            DisconnectPeerLocked(address, peer, []);
        }
    }

    public async ValueTask DisposeAsync()
    {
        await StopAsync();
        cts.Dispose();
    }
}
