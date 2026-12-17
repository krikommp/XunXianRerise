using System.Security.Cryptography;
using System.Text;
using XunXian.Gateway.Server;
using XunXian.Gateway.Transport;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class Phase4dGatewayNetworkTests
{
    [Test]
    static void safe_sender_fragments_retransmits_and_applies_sack_runs()
    {
        var key = SHA256.HashData("test-key"u8);
        var enc = new NativeQuickCrypt(key);
        var dec = new NativeQuickCrypt(key);

        var sender = new SafeSender(peerSlot: 3, channel: 0);
        var bigPayload = new byte[2500];
        for (int i = 0; i < bigPayload.Length; i++) bigPayload[i] = (byte)(i & 0xFF);

        var datagrams = sender.Queue(bigPayload, s => enc.Transform(s, decrypt: false));
        Check.Equal(3, datagrams.Count);
        Check.Equal(3, sender.UnackedDatagrams().Count);

        // Simulate out-of-order receipt at receiver: seq 0 and seq 2 arrive, seq 1 dropped
        var receiver = new SafeReceiver(channel: 0, localSlot: 3);
        var d0 = receiver.Feed(datagrams[0], s => dec.Transform(s, decrypt: true));
        Check.Equal(0, d0.Count);
        var d2 = receiver.Feed(datagrams[2], s => dec.Transform(s, decrypt: true));
        Check.Equal(0, d2.Count);

        var ack = receiver.BuildAck();
        Check.Equal((ushort)1, ack.DecodedNext);
        Check.Equal((ushort)0, ack.ConsumedNext);
        Check.Equal(2, ack.Runs.Length); // [missing=1, present=1]

        sender.ApplyAck(ack);
        var unacked = sender.UnackedDatagrams();
        Check.Equal(1, unacked.Count);
        Check.Equal((ushort)1, unacked[0].Sequence);

        // Retransmit seq 1 without re-encrypting
        var retry1 = sender.RetryBytes(1);
        var delivered = receiver.Feed(retry1, s => dec.Transform(s, decrypt: true));
        Check.Equal(1, delivered.Count);
        Check.Equal(bigPayload.Length, delivered[0].Length);
        Check.True(delivered[0].AsSpan().SequenceEqual(bigPayload));
    }

    [Test]
    static void native_app_codecs_roundtrip_gms_world_and_chat()
    {
        var loginReq = NativeAppCodecs.EncodeGmsLoginReq("hero01", "secret", authCode: "A1");
        var decLogin = NativeAppCodecs.DecodeGmsLoginReq(loginReq);
        Check.Equal("hero01", decLogin.Account);
        Check.Equal("secret", decLogin.Password);

        var loginReply = NativeAppCodecs.EncodeGmsLoginReply(0, 12, 3456);
        var decReply = NativeAppCodecs.DecodeGmsLoginReply(loginReply);
        Check.Equal((byte)0, decReply.ResultCode);
        Check.Equal(12u, decReply.ClientId!.Value);
        Check.Equal(3456UL, decReply.AccountId!.Value);

        var selReq = NativeAppCodecs.EncodeGmsSelectCharReq(9001, "md5");
        var decSel = NativeAppCodecs.DecodeGmsSelectCharReq(selReq);
        Check.Equal(9001L, decSel.CharacterId);

        var move = NativeAppCodecs.EncodeWorldMove(12.5f, 1.0f, 34.5f, 77);
        var decMove = NativeAppCodecs.DecodeWorldTask(move);
        Check.Equal((byte)4, decMove.Task);
        Check.Equal(12.5f, decMove.X);
        Check.Equal(77UL, decMove.AreaId);

        var chatReq = NativeAppCodecs.EncodePrivateChatReq("剑客乙", "你好");
        var decChatReq = NativeAppCodecs.DecodePrivateChatReq(chatReq);
        Check.Equal("剑客乙", decChatReq.PeerName);
        Check.Equal("你好", decChatReq.Text);

        var chatDel = NativeAppCodecs.EncodePrivateChatDelivery("剑客甲", "收到", vip: 2);
        var decChatDel = NativeAppCodecs.DecodePrivateChatDelivery(chatDel);
        Check.Equal("剑客甲", decChatDel.Sender);
        Check.Equal("收到", decChatDel.Text);
        Check.Equal(2, decChatDel.Vip);

        var noop0 = NativeTransportChannels.EncodeNoop(2, 1000, 0, 0);
        var frame0 = NativeTransportChannels.DecodeNoop(noop0, 2);
        var reply1 = NativeTransportChannels.BuildNoopReply(frame0, 2, 1020)!;
        var frame1 = NativeTransportChannels.DecodeNoop(reply1, 2);
        Check.Equal((byte)1, frame1.Stage);
        Check.Equal(1000u, frame1.EchoedAt);
        int rtt = NativeTransportChannels.UpdateRtt(20, 1040, frame1);
        Check.True(rtt >= 4);
    }

    [Test]
    static void udp_loopback_end_to_end_login_world_sight_chat_and_save()
    {
        RunUdpEndToEndAsync().GetAwaiter().GetResult();
    }

    [Test]
    static void local_line_routes_to_world() => RunUdpEndToEndAsync(true).GetAwaiter().GetResult();

    static async Task<LineTicket> EnterLine(int worldPort, LineTickets tickets)
    {
        using var line = new LocalLineHost(0, worldPort, tickets, 1);
        using var udp = new System.Net.Sockets.UdpClient(new System.Net.IPEndPoint(System.Net.IPAddress.Loopback,0));
        udp.Connect(System.Net.IPAddress.Loopback,line.Port);
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        async Task<byte[]> Receive() => (await udp.ReceiveAsync(timeout.Token)).Buffer;
        var pair = NativeTransport.GenerateDhKeyPair();
        var hello = NativeTransport.EncodeHello(pair.Public128,1,0);
        Array.Resize(ref hello,168);
        hello[0]=LineProtocol.Checksum(hello.AsSpan(1));
        udp.Send(hello);
        var reply = NativeTransport.DecodeChallenge(await Receive());
        var key = NativeTransport.DeriveSharedKey(pair.PrivateKey,reply.ServerPub128);
        var heartbeat = LineProtocol.Frame([0xe7, 0x54, 2, 1, 2, 3, 4, 5, 6, 7, 8, 9]);
        udp.Send(heartbeat);
        Check.True((await Receive()).SequenceEqual(heartbeat));
        var heartbeatProbe = await Receive();
        Check.True(heartbeatProbe.AsSpan(1).SequenceEqual(new byte[] { 0, 1, 2, 1, 2, 3, 4, 5, 6, 7, 8, 9 }));
        udp.Send(LineProtocol.Frame([4, 0, 0]));
        Check.True((await Receive()).AsSpan(1).SequenceEqual(new byte[] { 0x84, 0, 0, 0, 0, 0, 0 }));
        for (int i = 0; i < 3; i++) udp.Send(heartbeatProbe);
        Check.True((await Receive()).AsSpan(1).SequenceEqual(new byte[] { 8, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0 }));
        var proof = LineProtocol.ProofFrame(key,5,[4,0]);
        udp.Send(proof);
        var proofAck = await Receive();
        Check.Equal(23, proofAck.Length);
        Check.True(proofAck.AsSpan(1, 4).SequenceEqual(new byte[] { 8, 4, 0, 2 }));
        var stream=new NativeQuickCrypt(key);
        var probe=await Receive();
        Check.True(stream.Transform(probe.AsSpan(7),true).SequenceEqual(LineProtocol.EncodeVersionProbe(LineProtocol.LocalVersion)));
        var ticket=stream.Transform((await Receive()).AsSpan(7),true);
        uint id=System.Buffers.Binary.BinaryPrimitives.ReadUInt32LittleEndian(ticket.AsSpan(11));
        uint token = System.Buffers.Binary.BinaryPrimitives.ReadUInt32LittleEndian(ticket.AsSpan(7));
        var decoded = new LineTicket(id, System.Net.IPAddress.Loopback, (ushort)worldPort, token);
        Check.True(ticket.SequenceEqual(LineProtocol.EncodeTicket(decoded)));
        byte[] uplink = LineProtocol.Frame([0x86, 0xb4, 0x12]);
        udp.Send(uplink);
        Check.True((await Receive()).AsSpan(1).SequenceEqual(new byte[] { 0x85, 0xb4, 0x12, 1, 1, 0, 1, 0, 0 }));
        return decoded;
    }

    static async Task RunUdpEndToEndAsync(bool throughLine=false)
    {
        var saveDir = Directory.CreateTempSubdirectory("xx-phase4d-saves-");
        try
        {
            var plane = new OfflineControlPlane(saveDir.FullName);
            GatewayCharacters.Seed(plane, "alpha01", 101001);
            GatewayCharacters.Seed(plane, "beta02", 101002);
            using var scene = new SavedScene(Path.Combine(saveDir.FullName, "scene"), new SceneTemplate(1, 1, 20), 1);
            using var game = new OnlineGame(plane, scenes: (_, _) => scene);
            var server = new NativeGatewayServer(game);
            var tickets = throughLine ? new LineTickets() : null;
            await using var host = new NativeGatewayHost(server, host: "127.0.0.1", port: 0)
            {
                SightRadius = 20.0,
                Tickets = tickets
            };
            host.Start();

            await using var c1 = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await using var c2 = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            if (tickets != null)
            {
                var ticket = await EnterLine(host.BoundPort, tickets);
                await c1.ConnectAsync(clientId: ticket.ClientId, routePassword: ticket.RoutePassword);
                Check.Equal((byte)1, server.Sessions[c1.ServerSlot].RoutedLine!.Value);
                Check.True(!tickets.TryUse(ticket.ClientId, ticket.RoutePassword, ticket.Address, Environment.TickCount64, out _));
            }
            else await c1.ConnectAsync(clientId: 11);
            await c2.ConnectAsync(clientId: 22);

            await EnterWorldAsync(c1, "alpha01", 101001);
            await EnterWorldAsync(c2, "beta02", 101002);

            // Both spawned at (0,0,0) -> each receives the other's 0x71 0xB4 create packet
            var timeout = TimeSpan.FromSeconds(3);
            var (_, c1SeeC2) = await c1.ReceiveAppMessageAsync(timeout);
            var (_, c2SeeC1) = await c2.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0x71, c1SeeC2[0]);
            Check.Equal((byte)0xB4, c1SeeC2[1]);
            Check.Equal((byte)0x71, c2SeeC1[0]);
            Check.Equal((byte)0xB4, c2SeeC1[1]);

            // Private chat over Safe channel 1
            await c1.SendChannel1Async(NativeAppCodecs.EncodePrivateChatReq("beta02", "组队吗"));
            var (chatCh, chatRaw) = await c2.ReceiveAppMessageAsync(timeout);
            Check.Equal(1, chatCh);
            var chat = NativeAppCodecs.DecodePrivateChatDelivery(chatRaw);
            Check.Equal("alpha01", chat.Sender);
            Check.Equal("组队吗", chat.Text);

            // Move c2 far outside SightRadius (20.0) -> both c1 and c2 receive 0x71 0x80 out-of-sight
            await c2.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldMove(200f, 0f, 200f, 1));
            var (_, c1Leave) = await c1.ReceiveAppMessageAsync(timeout);
            var (_, c2Leave) = await c2.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0x71, c1Leave[0]);
            Check.Equal((byte)0x80, c1Leave[1]);
            Check.Equal((byte)0x71, c2Leave[0]);
            Check.Equal((byte)0x80, c2Leave[1]);

            // NOOP keepalive
            await c1.SendNoopAsync(5000);
            await Task.Delay(50);
            Check.True(c1.LastNoopReply != null);
            Check.Equal(0, c1.LastNoopReply!.Value.Slot);
            Check.Equal((byte)1, c1.LastNoopReply!.Value.Stage);

            // Return to selection -> persists v11 save via SavedScene.Snapshot and records world.log
            await c2.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldReturnToSelection());
            var (_, endReply) = await c2.ReceiveAppMessageAsync(timeout);
            Check.True(NativeAppCodecs.DecodeGmsEndGameReply(endReply));
            var savePath = Path.Combine(saveDir.FullName, "101002.v11.bin");
            Check.True(File.Exists(savePath));
            var savedDoc = SaveDocument.Parse(File.ReadAllBytes(savePath));
            Check.Equal(200f, (float)savedDoc.Scalar(1)!);
            Check.Equal(200f, (float)savedDoc.Scalar(3)!);
            Check.True(File.Exists(Path.Combine(saveDir.FullName, "scene", "1-1-1", "world.log")));

            await c1.CloseAsync();
            await c2.CloseAsync();
        }
        finally
        {
            saveDir.Delete(recursive: true);
        }
    }

    [Test]
    static void gateway_runner_parses_cli_options()
    {
        var opts = GatewayRunner.ParseOptions(["--host", "0.0.0.0", "--port", "7788", "--saves", "saves", "--sight-radius", "80"]);
        Check.Equal("0.0.0.0", opts.Host);
        Check.Equal(7788, opts.Port);
        Check.Equal("saves", opts.SaveDir);
        Check.Equal(80.0, opts.SightRadius);
    }
    internal static async Task EnterWorldAsync(NativeGatewayClient client, string account, ulong charId)
    {
        var t = TimeSpan.FromSeconds(3);
        await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsLoginReq(account, "pw123"));
        var (_, rLogin) = await client.ReceiveAppMessageAsync(t);
        Check.Equal((byte)0, NativeAppCodecs.DecodeGmsLoginReply(rLogin).ResultCode);
        _ = await client.ReceiveAppMessageAsync(t); // line list

        await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq());
        var (_, rCharInfo) = await client.ReceiveAppMessageAsync(t);
        Check.Equal((byte)0, NativeAppCodecs.DecodeGmsCharInfoReply(rCharInfo).ResultCode);
        _ = await client.ReceiveAppMessageAsync(t); // char preview

        await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsSelectCharReq((long)charId));
        var (_, rSel) = await client.ReceiveAppMessageAsync(t);
        Check.Equal((byte)0, NativeAppCodecs.DecodeGmsSelectCharReply(rSel).ResultCode);

        await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsStartGameReq());
        var (_, rVerify) = await client.ReceiveAppMessageAsync(t);
        int tid = NativeAppCodecs.DecodeGmsStartVerify(rVerify);

        await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsConfirmStartReq(tid));
        var (_, rStart) = await client.ReceiveAppMessageAsync(t);
        Check.Equal((byte)0, NativeAppCodecs.DecodeGmsStartResult(rStart).ResultCode);
        _ = await client.ReceiveAppMessageAsync(t); // 0x71 0xC9 load data
        _ = await client.ReceiveAppMessageAsync(t); // 0x71 0xCA scene init
        _ = await client.ReceiveAppMessageAsync(t); // 0x71 0xB4 self create
    }

}
