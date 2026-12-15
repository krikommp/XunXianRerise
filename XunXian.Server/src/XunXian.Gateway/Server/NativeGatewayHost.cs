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
        }
    }

    private async Task MaintenanceLoopAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            try
            {
                await Task.Delay(200, ct);
                if (udp == null) continue;
                var toSend = new List<(IPEndPoint Endpoint, byte[] Datagram)>();
                long nowMs = Environment.TickCount64;
                lock (gate)
                {
                    Gameplay?.Tick(nowMs / 1000.0);
                    foreach (var kv in sessionsByEndpoint.ToArray())
                    {
                        var session = kv.Value;
                        if (session.HandshakeState != PeerHandshakeState.Established) continue;
                        foreach (var (_, dg) in session.SendChannel0.UnackedDatagrams())
                        {
                            toSend.Add((kv.Key, dg));
                        }
                        foreach (var (_, dg) in session.SendChannel1.UnackedDatagrams())
                        {
                            toSend.Add((kv.Key, dg));
                        }
                        if (nowMs - session.LastActivityMs > DropTimeoutMs)
                        {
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
                int assignedSlot = nextSlot++;
                if (assignedSlot >= 8192) assignedSlot = 1;
                var (sPriv, sPub) = NativeTransport.GenerateDhKeyPair();
                var shared = NativeTransport.DeriveSharedKey(sPriv, hello.ClientPub128);

                var session = new GatewayPeerSession(assignedSlot)
                {
                    ClientId = (int)hello.ClientId,
                    RemoteEndPoint = remote,
                    HandshakeState = PeerHandshakeState.AwaitProof,
                    ServerDhPrivate = sPriv,
                    SharedKey = shared,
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
                var key = SHA256.HashData(peer.SharedKey);
                peer.RecvCrypt = new NativeQuickCrypt(key);
                peer.SendCrypt = new NativeQuickCrypt(key);
                peer.HandshakeState = PeerHandshakeState.Established;
                outbound.Add((remote, NativeTransport.EncodeProofAck(proof.Counter, peer.PeerSlot)));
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
                    0 => peer.Channel0.Feed(raw, s => peer.RecvCrypt!.Transform(s, decrypt: true)),
                    1 => peer.Channel1.Feed(raw, s => peer.RecvCrypt!.Transform(s, decrypt: true)),
                    2 => peer.Channel2.Feed(raw),
                    3 => peer.Channel3.Feed(raw),
                    _ => []
                };

                var ackChannels = new Dictionary<int, SafeAck>();
                if (peer.Channel0.AckNeeded) ackChannels[0] = peer.Channel0.BuildAck();
                if (peer.Channel1.AckNeeded) ackChannels[1] = peer.Channel1.BuildAck();
                if (ackChannels.Count > 0)
                {
                    outbound.Add((remote, NativeTransportChannels.EncodeAck5(peer.PeerSlot, ackChannels)));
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
            if (d.Target.RemoteEndPoint == null || d.Target.SendCrypt == null) continue;
            var sender = d.Channel == 1 ? d.Target.SendChannel1 : d.Target.SendChannel0;
            var datagrams = sender.Queue(d.Payload, s => d.Target.SendCrypt.Transform(s, decrypt: false));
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
            Server.Handlers.PersistSessionSave(peer);
            var deliveries = new List<OutboundDelivery>();
            Server.Handlers.RemoveFromSight(peer, Server.Sessions.Values.ToArray(), deliveries);
            EnqueueDeliveries(deliveries, outbound);
            peer.InWorld = false;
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
            try { await maintenanceTask; } catch { }
        }
    }

    public async ValueTask DisposeAsync()
    {
        await StopAsync();
        cts.Dispose();
    }
}
