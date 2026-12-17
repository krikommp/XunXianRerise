using XunXian.Core;
using System.Buffers.Binary;
using System.Text;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Server;
using XunXian.Gateway.Session;
using XunXian.Protocol;
using XunXian.Gateway.Transport;
using XunXian.Resources.Mount;
using XunXian.Resources.World;
using XunXian.Runtime.Scenes;

namespace Server;

static class Phase4cGatewayResidentTests
{
    static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void native_transport_channels_ack5_noop_and_safe_receiver()
    {
        var noop = NativeTransportChannels.EncodeNoop(peerSlot: 5, sentAt: 1000, echoedAt: 0, stage: 0);
        var frame = NativeTransportChannels.DecodeNoop(noop);
        Check.Equal(5, frame.Slot);
        Check.Equal(1000u, frame.SentAt);
        Check.Equal((byte)0, frame.Stage);

        var ackFrame = NativeTransportChannels.EncodeAck5(5, new Dictionary<int, SafeAck>
        {
            [0] = new SafeAck(10, 8, [1, 1]),
            [1] = new SafeAck(3, 3, []),
        });
        var (ackSlot, ackMap) = NativeTransportChannels.DecodeAck5(ackFrame);
        Check.Equal(5, ackSlot);
        Check.Equal((ushort)10, ackMap[0].DecodedNext);
        Check.Equal(2, ackMap[0].Runs.Length);

        var receiver = new SafeReceiver(channel: 0, localSlot: 5);
        byte[] BuildData(ushort seq, string text)
        {
            var payload = Encoding.UTF8.GetBytes(text);
            var body = new byte[6 + payload.Length];
            NativeTransport.PackHeader(NativeTransport.FrameData, 5, 0).CopyTo(body, 0);
            BinaryPrimitives.WriteUInt16LittleEndian(body.AsSpan(3, 2), seq);
            body[5] = 0;
            payload.CopyTo(body, 6);
            return NativeTransport.SealFrame(body);
        }

        // Feed seq 1 out of order first, then seq 0
        Check.Equal(0, receiver.Feed(BuildData(1, "second"), s => s.ToArray()).Count);
        var delivered = receiver.Feed(BuildData(0, "first"), s => s.ToArray());
        Check.Equal(2, delivered.Count);
        Check.Equal("first", Encoding.UTF8.GetString(delivered[0]));
        Check.Equal("second", Encoding.UTF8.GetString(delivered[1]));
        Check.Equal((ushort)2, receiver.ConsumedSequence);
    }

    [Test]
    static void gateway_sight_lobby_world_entry_and_server_session()
    {
        var plane = new XunXian.Runtime.ControlPlane.OfflineControlPlane();
        using var game = new OnlineGame(plane);
        var server = new NativeGatewayServer(game);
        var session = new GatewayPeerSession(2) { ClientId = 100, OriginalClient = true };
        server.Sessions.Add(2, session);
        const string account = "hero01";
        plane.WriteSave("9001", SaveWriter.EncodePlayerSave(9001, XunXian.Runtime.ControlPlane.OfflineCharacters.AccountId(account), "测试剑客",
            sceneId: 1, gzsIndex: 1, positionXyz: [10, 0, 10]));
        server.Handlers.DispatchChannel(session, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsLoginReq(account, "pw")), server.Sessions.Values, 60);
        var lineReplies = server.Handlers.DispatchChannel(session, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, [0x07]), server.Sessions.Values, 60).Select(d => NativeAppCodecs.EncodeServerMessage(d.Message)).ToList();
        Check.Equal(1, lineReplies.Count);
        Check.Equal(NativeAppCodecs.EncodeServerMessage(new GmsLineList(1)).Length, lineReplies[0].Length);
        Check.Equal((byte)7, lineReplies[0][1]);
        var previewReplies = server.Handlers.DispatchChannel(session, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq()), server.Sessions.Values, 60)
            .Select(d => NativeAppCodecs.EncodeServerMessage(d.Message)).Where(packet => packet[2] == 0).ToList();
        Check.Equal(1, previewReplies.Count);
        Check.Equal((byte)0x70, previewReplies[0][0]);
        Check.Equal((byte)0x04, previewReplies[0][1]);

        var create = NativeAppCodecs.EncodeServerMessage(new PlayerCreate(
            1, 4, 1, 3, (10f, 0f, 10f), 1UL, 9001UL, "测试剑客"));
        Check.Equal(112, create.Length);
        Check.Equal((byte)0x71, create[0]);
        Check.Equal((byte)0xB4, create[1]);

        var peers = new[]
        {
            new SightSnapshotPeer(9001, 1, new Vec3F(10f, 0f, 10f)),
            new SightSnapshotPeer(9002, 2, new Vec3F(12f, 0f, 12f)),
            new SightSnapshotPeer(9003, 3, new Vec3F(200f, 0f, 200f)),
        };
        var objs = new[] { new SightSnapshotObject(50, 11f, 11f) };
        var query = SceneSight.Nearby(peers, objs, radius: 10.0, singleObserver: peers[0]).Single();
        Check.True(query.NearbyPlayers.ContainsKey(2));
        Check.True(!query.NearbyPlayers.ContainsKey(3));
        Check.True(query.NearbyObjects.ContainsKey(50));

        var diff1 = game.Sight.UpdateObserver(query);
        Check.Equal(1, diff1.EnteredPlayers.Count);
        Check.Equal(2, diff1.EnteredPlayers[0]);
    }

    [Test]
    static void resident_scene_service_gameplay_runtime_and_position_worker()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase4c-res-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            var dyn = Directory.CreateDirectory(Path.Combine(dir.FullName, "dynamicmb"));
            var script = Directory.CreateDirectory(Path.Combine(dir.FullName, "script"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            File.WriteAllBytes(Path.Combine(dyn.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));

            using var res = new WorldResources(dir.FullName, ["mb", "dynamicmb", "script"]);
            var world = WorldResourceSnapshot.Load(res);

            var service = new ResidentSceneService(world);
            var state = service.EnsureScene(sceneId: 1, sceneAutoId: 1);
            state.SetDwordTemp(10, 42);
            Check.Equal(42L, state.GetDwordTemp(10));

            service.RegisterTimer(1, new ResidentTimerEntry(1, 100, "OnTick", 5.0, 10.0, Repeating: true));
            var runtime = new GameplayRuntime(service);
            var tick1 = runtime.Tick(9.0);
            Check.Equal(0, tick1.FiredTimers);
            var tick2 = runtime.Tick(10.0);
            Check.Equal(1, tick2.FiredTimers);
            var tick3 = runtime.Tick(15.0);
            Check.Equal(1, tick3.FiredTimers);

            var worker = new PositionWorker();
            var start = worker.StartFlight(new PositionStepRequest(1, new Vec3F(0, 0, 0), new Vec3F(10, 0, 0), 2f, 0.0, 0));
            Check.True(!start.Arrived);
            var step = worker.AdvanceFlight(1, new Vec3F(10, 0, 0));
            Check.True(step != null);
            Check.True(step!.Position.X > 0f);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
