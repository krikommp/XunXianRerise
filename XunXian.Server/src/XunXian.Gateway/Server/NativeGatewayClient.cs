using System.Collections.Concurrent;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Server;

public sealed class NativeGatewayClient : IAsyncDisposable
{
    private readonly UdpClient udp;
    private readonly IPEndPoint serverEndPoint;
    private readonly ConcurrentQueue<(int Channel, byte[] Payload)> inbox = new();
    private readonly SemaphoreSlim inboxSignal = new(0);
    private readonly CancellationTokenSource cts = new();
    private readonly object sendGate = new();
    private Task? receiveTask;

    private NativeQuickCrypt? sendCrypt0;
    private NativeQuickCrypt? sendCrypt1;
    private NativeQuickCrypt? recvCrypt0;
    private NativeQuickCrypt? recvCrypt1;
    private SafeSender? sendCh0;
    private SafeSender? sendCh1;
    private SafeReceiver? recvCh0;
    private SafeReceiver? recvCh1;
    private TaskCompletionSource<byte[]>? handshakeTcs;

    public int ServerSlot { get; private set; }
    public byte[]? SharedKey { get; private set; }
    public NoopFrame? LastNoopReply { get; private set; }

    public NativeGatewayClient(string host, int port)
    {
        serverEndPoint = new IPEndPoint(IPAddress.Parse(host), port);
        udp = new UdpClient(new IPEndPoint(IPAddress.Loopback, 0));
    }

    public async Task ConnectAsync(uint clientId = 1, uint routePassword = 0x1234, CancellationToken ct = default)
    {
        var (priv, pub) = NativeTransport.GenerateDhKeyPair();
        handshakeTcs = new TaskCompletionSource<byte[]>(TaskCreationOptions.RunContinuationsAsynchronously);
        receiveTask = Task.Run(() => ReceiveLoopAsync(cts.Token));

        var hello = NativeTransport.EncodeHello(pub, clientId, routePassword);
        await udp.SendAsync(hello, serverEndPoint, ct);

        var challengeRaw = await handshakeTcs.Task.WaitAsync(ct);
        var challenge = NativeTransport.DecodeChallenge(challengeRaw);
        ServerSlot = challenge.ServerSlot;
        SharedKey = NativeTransport.DeriveSharedKey(priv, challenge.ServerPub128);

        sendCrypt0 = new NativeQuickCrypt(SharedKey);
        sendCrypt1 = new NativeQuickCrypt(SharedKey);
        recvCrypt0 = new NativeQuickCrypt(SharedKey);
        recvCrypt1 = new NativeQuickCrypt(SharedKey);
        sendCh0 = new SafeSender(ServerSlot, 0);
        sendCh1 = new SafeSender(ServerSlot, 1);
        recvCh0 = new SafeReceiver(0, 0);
        recvCh1 = new SafeReceiver(1, 0);

        handshakeTcs = new TaskCompletionSource<byte[]>(TaskCreationOptions.RunContinuationsAsynchronously);
        var proof = NativeTransport.EncodeProof(SharedKey, counter: 1, peerSlot: ServerSlot);
        await udp.SendAsync(proof, serverEndPoint, ct);

        var proofAckRaw = await handshakeTcs.Task.WaitAsync(ct);
        _ = NativeTransport.DecodeProofAck(proofAckRaw);
        handshakeTcs = null;
    }

    public async Task SendRoutedAsync(byte routeIdx, byte[] body, CancellationToken ct = default)
    {
        var wrapped = NativeAppCodecs.WrapClientRoute(routeIdx, body);
        byte[][] datagrams;
        lock (sendGate)
        {
            datagrams = sendCh0!.Queue(wrapped, s => sendCrypt0!.Transform(s, decrypt: false)).ToArray();
        }
        foreach (var dg in datagrams)
        {
            await udp.SendAsync(dg, serverEndPoint, ct);
        }
    }

    public async Task SendChannel1Async(byte[] body, CancellationToken ct = default)
    {
        byte[][] datagrams;
        lock (sendGate)
        {
            datagrams = sendCh1!.Queue(body, s => sendCrypt1!.Transform(s, decrypt: false)).ToArray();
        }
        foreach (var dg in datagrams)
        {
            await udp.SendAsync(dg, serverEndPoint, ct);
        }
    }

    public async Task SendNoopAsync(uint sentAtMs, CancellationToken ct = default)
    {
        var noop = NativeTransportChannels.EncodeNoop(ServerSlot, sentAtMs, 0, 0);
        await udp.SendAsync(noop, serverEndPoint, ct);
    }

    public async Task<(int Channel, byte[] Payload)> ReceiveAppMessageAsync(TimeSpan timeout, CancellationToken ct = default)
    {
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(ct);
        linked.CancelAfter(timeout);
        await inboxSignal.WaitAsync(linked.Token);
        if (inbox.TryDequeue(out var msg)) return msg;
        throw new InvalidOperationException("inbox signal mismatch");
    }

    public async Task CloseAsync(uint reason = 0)
    {
        if (ServerSlot > 0)
        {
            var close = NativeTransport.EncodeClose(ServerSlot, reason);
            await udp.SendAsync(close, serverEndPoint);
        }
    }

    private async Task ReceiveLoopAsync(CancellationToken ct)
    {
        while (!ct.IsCancellationRequested)
        {
            try
            {
                var res = await udp.ReceiveAsync(ct);
                var raw = res.Buffer;
                if (raw.Length < 4) continue;
                var (kind, _, channel) = NativeTransport.OpenFrame(raw);

                if (kind is NativeTransport.FrameChallenge or NativeTransport.FrameProof)
                {
                    handshakeTcs?.TrySetResult(raw);
                    continue;
                }
                if (kind == NativeTransport.FrameNoop)
                {
                    LastNoopReply = NativeTransportChannels.DecodeNoop(raw, ServerSlot);
                    continue;
                }
                if (kind == NativeTransport.FrameAck5)
                {
                    var (_, acks) = NativeTransportChannels.DecodeAck5(raw);
                    lock (sendGate)
                    {
                        if (acks.TryGetValue(0, out var a0)) sendCh0?.ApplyAck(a0);
                        if (acks.TryGetValue(1, out var a1)) sendCh1?.ApplyAck(a1);
                    }
                    continue;
                }
                if (kind == NativeTransport.FrameData && (channel == 0 || channel == 1))
                {
                    var receiver = channel == 1 ? recvCh1 : recvCh0;
                    var decryptor = channel == 1 ? recvCrypt1 : recvCrypt0;
                    if (receiver == null || decryptor == null) continue;
                    var msgs = receiver.Feed(raw, s => decryptor.Transform(s, decrypt: true));
                    if (receiver.AckNeeded)
                    {
                        var ack = NativeTransportChannels.EncodeAck5(ServerSlot, new Dictionary<int, SafeAck>
                        {
                            [channel] = receiver.BuildAck()
                        });
                        await udp.SendAsync(ack, serverEndPoint, ct);
                    }
                    foreach (var m in msgs)
                    {
                        inbox.Enqueue((channel, m));
                        inboxSignal.Release();
                    }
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

    public async ValueTask DisposeAsync()
    {
        cts.Cancel();
        udp.Dispose();
        if (receiveTask != null)
        {
            try { await receiveTask; } catch { }
        }
        cts.Dispose();
        inboxSignal.Dispose();
    }
}
