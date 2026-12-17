using System.Buffers.Binary;
using System.Text;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Server;
using XunXian.Gateway.Transport;
using XunXian.Persistence;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class M6EndToEndGatewayTests
{
    static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void loopback_udp_end_to_end_login_move_combat_quest_and_reconnect_recovery()
    {
        RunEndToEndAsync().GetAwaiter().GetResult();
    }

    static async Task RunEndToEndAsync()
    {
        var saveDir = Directory.CreateTempSubdirectory("xx-m6-e2e-");
        try
        {
            var plane = new OfflineControlPlane(saveDir.FullName);
            GatewayCharacters.Seed(plane, "m6hero1", 201001);
            GatewayCharacters.Seed(plane, "m6hero2", 201002);
            using var scene = new SavedScene(Path.Combine(saveDir.FullName, "scene"), new SceneTemplate(1, 1, 30), 1);
            using var game = new OnlineGame(plane, scenes: (_, _) => scene);
            var server = new NativeGatewayServer(game);
            server.Handlers.Game.Quests.Rules = new([new(501)]);
            GatewayCharacters.Learn(plane, 201001, 2045);
            server.Handlers.Combat.ConfigureSkills(new GatewaySkillFixture());

            await using var host = new NativeGatewayHost(server, host: "127.0.0.1", port: 0)
            {
                SightRadius = 30.0,
            };
            host.Start();

            var timeout = TimeSpan.FromSeconds(3);

            static async Task<byte[]> EnterWorldAsync(NativeGatewayClient client, string account, ulong charId, TimeSpan t)
            {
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
                var (_, loadData) = await client.ReceiveAppMessageAsync(t); // 0x71 0xC9 load data
                _ = await client.ReceiveAppMessageAsync(t); // 0x71 0xCA scene init
                _ = await client.ReceiveAppMessageAsync(t); // 0x71 0xB4 self create
                return loadData;
            }

            await using var c1 = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await using var c2 = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await c1.ConnectAsync(clientId: 101);
            await c2.ConnectAsync(clientId: 102);

            await EnterWorldAsync(c1, "m6hero1", 201001, timeout);
            await EnterWorldAsync(c2, "m6hero2", 201002, timeout);

            // Sight exchange: both see each other's 0x71 0xB4
            var (_, c1SeeC2) = await c1.ReceiveAppMessageAsync(timeout);
            var (_, c2SeeC1) = await c2.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0x71, c1SeeC2[0]);
            Check.Equal((byte)0xB4, c1SeeC2[1]);
            ushort c2AutoId = BinaryPrimitives.ReadUInt16LittleEndian(c1SeeC2.AsSpan(2, 2));
            Check.Equal((byte)0x71, c2SeeC1[0]);
            Check.Equal((byte)0xB4, c2SeeC1[1]);

            // Move c1 to (5, 0, 5)
            await c1.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldMove(5f, 0f, 5f, 1));

            var (_, facing) = await c2.ReceiveAppMessageAsync(timeout);
            var (_, movement) = await c2.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0x83, facing[1]);
            Check.Equal((ushort)(0x8000 | 225), BinaryPrimitives.ReadUInt16LittleEndian(facing.AsSpan(4)));
            Check.Equal((byte)0x81, movement[1]);
            Check.Equal(5f, BinaryPrimitives.ReadSingleLittleEndian(movement.AsSpan(5)));
            Check.Equal(5f, BinaryPrimitives.ReadSingleLittleEndian(movement.AsSpan(13)));

            // Cast skill 2045 from c1 targeting c2
            var skillBody = new byte[52];
            skillBody[0] = 0x4A;
            skillBody[1] = 0x02;
            BinaryPrimitives.WriteUInt16LittleEndian(skillBody.AsSpan(2, 2), 2045);
            BinaryPrimitives.WriteUInt16LittleEndian(skillBody.AsSpan(4, 2), c2AutoId);
            BinaryPrimitives.WriteUInt32LittleEndian(skillBody.AsSpan(6, 4), 100u);
            await c1.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, skillBody);

            // Facing, start and cooldown precede the timed resource and hit checkpoints.
            Check.Equal((byte)0x83, (await c1.ReceiveAppMessageAsync(timeout)).Item2[1]);
            var (_, castSelfPkt) = await c1.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0xBF, (await c1.ReceiveAppMessageAsync(timeout)).Item2[1]);
            var (_, mpPkt) = await c1.ReceiveAppMessageAsync(timeout);
            var (_, targetHpForC1) = await c1.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0x71, mpPkt[0]);
            Check.Equal((byte)0xB6, mpPkt[1]);
            Check.Equal(470, BinaryPrimitives.ReadInt32LittleEndian(mpPkt.AsSpan(4, 4)));
            Check.Equal((byte)0x71, castSelfPkt[0]);
            Check.Equal((byte)0x88, castSelfPkt[1]);
            Check.Equal((byte)0x71, targetHpForC1[0]);
            Check.Equal((byte)0xB6, targetHpForC1[1]);
            Check.Equal(880, BinaryPrimitives.ReadInt32LittleEndian(targetHpForC1.AsSpan(4, 4)));

            // c2 receives SkillStart, HP update (880), FightStatus(true)
            Check.Equal((byte)0x83, (await c2.ReceiveAppMessageAsync(timeout)).Item2[1]);
            var (_, castC2Pkt) = await c2.ReceiveAppMessageAsync(timeout);
            var (_, hpC2Pkt) = await c2.ReceiveAppMessageAsync(timeout);
            var (_, fightC2Pkt) = await c2.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0x88, castC2Pkt[1]);
            Check.Equal(880, BinaryPrimitives.ReadInt32LittleEndian(hpC2Pkt.AsSpan(4, 4)));
            Check.Equal((byte)0x85, fightC2Pkt[1]);
            Check.Equal((ushort)1, BinaryPrimitives.ReadUInt16LittleEndian(fightC2Pkt.AsSpan(5, 2)));

            // Immediate recast within 2s cooldown is rejected with FightStatus(false)
            await c1.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, skillBody);
            var (_, cdRejectPkt) = await c1.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0x85, cdRejectPkt[1]);
            Check.Equal((ushort)0, BinaryPrimitives.ReadUInt16LittleEndian(cdRejectPkt.AsSpan(5, 2)));

            // Native Quest accept over UDP (0x29 0x02): quest 501 -> status 2
            var questBody = new byte[9];
            questBody[0] = 0x29;
            questBody[1] = 0x02;
            BinaryPrimitives.WriteUInt16LittleEndian(questBody.AsSpan(2, 2), 501);
            await c1.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, questBody);
            var (_, questAdded) = await c1.ReceiveAppMessageAsync(timeout);
            var (_, questStatus) = await c1.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0xCB, questAdded[1]);
            Check.Equal((byte)0x07, questAdded[2]);
            Check.Equal((byte)0xB7, questStatus[1]);
            Check.Equal((byte)0x04, questStatus[2]);
            Check.Equal((byte)2, questStatus[5]);

            // Return to selection -> persists save
            await c1.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, NativeAppCodecs.EncodeWorldReturnToSelection());
            var (_, endReply) = await c1.ReceiveAppMessageAsync(timeout);
            Check.True(NativeAppCodecs.DecodeGmsEndGameReply(endReply));

            var savedBlob = plane.ReadSave("201001");
            Check.True(savedBlob != null);
            var parsed = SaveDocument.Parse(savedBlob!);
            Check.Equal(5f, (float)parsed.Scalar(1)!);
            Check.Equal(5f, (float)parsed.Scalar(3)!);

            // Reconnect fresh client and verify recovered save in LoadData
            await using var c1Re = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await c1Re.ConnectAsync(clientId: 103);
            var reloadedLoadData = await EnterWorldAsync(c1Re, "m6hero1", 201001, timeout);
            // 0x71 0xC9 [0:1][mode:1][flag:1][val:4][blob...]
            var reloadedDoc = SaveDocument.Parse(reloadedLoadData.AsSpan(9).ToArray());
            Check.Equal(5f, (float)reloadedDoc.Scalar(1)!);
            Check.Equal(5f, (float)reloadedDoc.Scalar(3)!);

            await c1.CloseAsync();
            await c2.CloseAsync();
            await c1Re.CloseAsync();
        }
        finally
        {
            saveDir.Delete(recursive: true);
        }
    }

    [Test]
    static void original_client_0x81_handshake_and_world_load_projection()
    {
        RunOriginalClientTestAsync().GetAwaiter().GetResult();
    }

    static async Task RunOriginalClientTestAsync()
    {
        var saveDir = Directory.CreateTempSubdirectory("xx-m6-orig-");
        try
        {
            var plane = new OfflineControlPlane(saveDir.FullName);
            using var scene = new SavedScene(Path.Combine(saveDir.FullName, "scene-80-1"), new SceneTemplate(80, 1, 60), 1);
            var saveBlob = SaveWriter.EncodePlayerSave(
                onlyId: 90011,
                accountId: OfflineCharacters.AccountId("orig1"),
                characterName: "原版测试",
                sceneId: 80,
                gzsIndex: 1,
                positionXyz: [100f, 10f, 200f],
                safeAtbs: new Dictionary<int, int>
                {
                    [PlayerAttributeIds.Model] = 4,
                    [PlayerAttributeIds.Level] = 10,
                    [PlayerAttributeIds.Career] = 3,
                    [PlayerAttributeIds.LineFlag] = 1,
                    [PlayerAttributeIds.GzsIndex] = 1,
                });
            plane.WriteSave("90011", saveBlob);

            using var game = new OnlineGame(plane, scenes: (_, _) => scene);
            var server = new NativeGatewayServer(game);
            await using var host = new NativeGatewayHost(server, host: "127.0.0.1", port: 0);
            host.Start();

            using var udp = new System.Net.Sockets.UdpClient(new System.Net.IPEndPoint(System.Net.IPAddress.Loopback, 0));
            var serverEp = new System.Net.IPEndPoint(System.Net.IPAddress.Loopback, host.BoundPort);
            var (priv, pub) = NativeTransport.GenerateDhKeyPair();
            var hello = NativeTransport.EncodeHello(pub, 90011, 0x1234);
            var body = new byte[hello.Length - 1];
            hello.AsSpan(1).CopyTo(body);
            body[0] = 0x81;
            var hello81 = NativeTransport.SealFrame(body);
            await udp.SendAsync(hello81, serverEp);

            var challengeRes = await udp.ReceiveAsync();
            var challenge = NativeTransport.DecodeChallenge(challengeRes.Buffer);
            var sharedKey = NativeTransport.DeriveSharedKey(priv, challenge.ServerPub128);
            var txCrypt = new NativeQuickCrypt(sharedKey);
            var rxCrypt = new NativeQuickCrypt(sharedKey);
            var sender = new SafeSender(challenge.ServerSlot, 0);
            var receiver = new SafeReceiver(0, 0);

            async Task SendGmsAsync(byte[] gmsBody)
            {
                var routed = NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteGms, gmsBody);
                foreach (var dg in sender.Queue(routed, s => txCrypt.Transform(s, decrypt: false)))
                {
                    await udp.SendAsync(dg, serverEp);
                }
            }

            async Task<List<byte[]>> ReceiveAsync(int count)
            {
                var msgs = new List<byte[]>();
                var deadline = DateTime.UtcNow.AddSeconds(3);
                while (msgs.Count < count)
                {
                    var remaining = deadline - DateTime.UtcNow;
                    Check.True(remaining > TimeSpan.Zero);
                    var pkt = await udp.ReceiveAsync().WaitAsync(remaining);
                    var (kind, _, _) = NativeTransport.OpenFrame(pkt.Buffer);
                    if (kind == NativeTransport.FrameAck5)
                    {
                        var (_, acks) = NativeTransportChannels.DecodeAck5(pkt.Buffer);
                        if (acks.TryGetValue(0, out var a0)) sender.ApplyAck(a0);
                    }
                    else if (kind == NativeTransport.FrameData)
                    {
                        var decoded = receiver.Feed(pkt.Buffer, s => rxCrypt.Transform(s, decrypt: true));
                        var ack = NativeTransportChannels.EncodeAck5(challenge.ServerSlot, new Dictionary<int, SafeAck> { [0] = receiver.BuildAck() });
                        await udp.SendAsync(ack, serverEp);
                        msgs.AddRange(decoded);
                    }
                }
                return msgs;
            }

            await SendGmsAsync(NativeAppCodecs.EncodeGmsLoginReq("orig1", "pw"));
            var loginReplies = await ReceiveAsync(1);
            Check.Equal((byte)1, NativeAppCodecs.DecodeGmsLoginReply(loginReplies[0]).ResultCode);

            await SendGmsAsync(NativeAppCodecs.EncodeGmsCharInfoReq());
            var charReplies = await ReceiveAsync(2);
            Check.Equal((byte)0x70, charReplies[0][0]);
            Check.Equal((byte)0x04, charReplies[0][1]);
            Check.Equal((byte)0x00, charReplies[0][2]);
            Check.Equal(90011UL, NativeAppCodecs.DecodeGmsCharInfoReply(charReplies[1]).CharacterId!.Value);

            await SendGmsAsync([0x18]);
            var tid = NativeAppCodecs.DecodeGmsStartVerify((await ReceiveAsync(1))[0]);
            await SendGmsAsync(NativeAppCodecs.EncodeGmsSelectCharReq(90011));
            _ = await ReceiveAsync(1);
            await SendGmsAsync([0x08, 0x01]);
            var lineReply = (await ReceiveAsync(1))[0];
            Check.True(lineReply.AsSpan().SequenceEqual(new byte[] { 0x70, 0x08, 0x01 }));

            await SendGmsAsync(NativeAppCodecs.EncodeGmsConfirmStartReq(tid));
            var worldMsgs = new List<byte[]>();
            while (worldMsgs.Count == 0 || worldMsgs[^1][1] != 0x05)
            {
                worldMsgs.AddRange(await ReceiveAsync(1));
            }
            Check.Equal((byte)0x70, worldMsgs[0][0]);
            Check.Equal((byte)0xC9, worldMsgs[0][1]);
            Check.Equal((byte)0x01, worldMsgs[0][3]); // mode 1
            Check.Equal((byte)0xCA, worldMsgs[^4][1]);
            Check.Equal((ushort)80, BinaryPrimitives.ReadUInt16LittleEndian(worldMsgs[^4].AsSpan(3, 2)));
            Check.Equal((byte)0xB4, worldMsgs[^3][1]);
            Check.Equal((byte)0x85, worldMsgs[^2][1]);
            Check.Equal((byte)0x22, worldMsgs[^2][4]);
            Check.True(NativeAppCodecs.DecodeGmsStartResult(worldMsgs[^1]).ResultCode == 1);
        }
        finally
        {
            saveDir.Delete(recursive: true);
        }
    }

    [Test]
    static void field_combat_npc_kill_ai_counterattack_loot_and_revival()
    {
        RunFieldCombatTestAsync().GetAwaiter().GetResult();
    }

    static async Task RunFieldCombatTestAsync()
    {
        var saveDir = Directory.CreateTempSubdirectory("xx-m6-field-");
        try
        {
            var mbDir = Directory.CreateDirectory(Path.Combine(saveDir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mbDir.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            using var res = new WorldResources(saveDir.FullName, ["mb"]);
            var tableSet = TableSet.Load(res, "mb");

            var fieldEngine = new XunXian.Runtime.Combat.FieldCombatEngine(tableSet.Manager);

            var plane = new OfflineControlPlane(saveDir.FullName);
            GatewayCharacters.Seed(plane, "field1", 101001, 10, 10);
            GatewayCharacters.Seed(plane, "field2", 101002, 10, 10);
            using var scene = new SavedScene(Path.Combine(saveDir.FullName, "scene-1-1"), new SceneTemplate(1, 1, 60), 1);
            using var game = new OnlineGame(plane, field: fieldEngine, scenes: (_, _) => scene);
            var server = new NativeGatewayServer(game);
            GatewayCharacters.Learn(plane, 101001, 4001);
            server.Handlers.Combat.ConfigureSkills(new GatewaySkillFixture());
            server.Handlers.Combat.World.Maps = new FieldMapFixture();
            server.Handlers.Combat.World.Enter(1, 1);
            var npc = server.Handlers.Combat.World.Npcs.Single();

            await using var host = new NativeGatewayHost(server, host: "127.0.0.1", port: 0);
            host.Start();

            await using var client = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await client.ConnectAsync(clientId: 201);
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsLoginReq("field1", "pw"));
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3)); // login
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3)); // lines
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq());
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3)); // charinfo
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3)); // preview
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsSelectCharReq(101001));
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3));
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsStartGameReq());
            int tid = NativeAppCodecs.DecodeGmsStartVerify((await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3))).Payload);
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsConfirmStartReq(tid));
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3)); // start
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3)); // load
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3)); // scene
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3)); // self create

            var session = server.Sessions.Values.Single();
            Check.Equal(1, session.SceneId);
            await using var witness = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await witness.ConnectAsync(clientId: 202);
            await Phase4dGatewayNetworkTests.EnterWorldAsync(witness, "field2", 101002);
            static async Task<byte[]> Until(NativeGatewayClient c, Func<byte[], bool> match)
            {
                var end = DateTime.UtcNow.AddSeconds(5);
                while (DateTime.UtcNow < end)
                {
                    var (_, packet) = await c.ReceiveAppMessageAsync(end - DateTime.UtcNow);
                    if (match(packet)) return packet;
                }
                throw new TimeoutException();
            }
            static int Actor(byte[] packet) => BinaryPrimitives.ReadUInt16LittleEndian(packet.AsSpan(2));
            await Until(witness, packet => packet[1] == 0xB4 && Actor(packet) == npc.ObjectId);

            var cast = new byte[52];
            cast[0] = 0x4A; cast[1] = 0x02;
            BinaryPrimitives.WriteUInt16LittleEndian(cast.AsSpan(2, 2), 4001);
            BinaryPrimitives.WriteUInt16LittleEndian(cast.AsSpan(4, 2), (ushort)npc.ObjectId);
            await client.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, cast);

            bool sawDeath = false;
            bool sawDrop = false;
            var deadline = DateTime.UtcNow.AddSeconds(3);
            while (DateTime.UtcNow < deadline && (!sawDeath || !sawDrop))
            {
                var (_, pkt) = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(2));
                if (pkt.Length == 5 && pkt[1] == 0x80 && pkt[4] == 1) sawDeath = true;
                if (pkt.Length == 10 && pkt[1] == 0x8D) sawDrop = true;
            }
            Check.True(sawDeath && sawDrop);
            Check.True(!npc.Actor.IsAlive);
            await Until(witness, p => p[1] == 0x80 && p[4] == 1 && Actor(p) == npc.ObjectId);
            foreach (var c in new[] { client, witness })
                await Until(c, p => p[1] == 0x80 && Actor(p) == npc.ObjectId);
            var fresh = await Until(client, p => p[1] == 0xB4);
            var observed = await Until(witness, p => p[1] == 0xB4);
            Check.True(fresh.SequenceEqual(observed));
            Check.True(Actor(fresh) != npc.ObjectId);
            int previousId = session.AutoId;
            await client.CloseAsync();
            await Until(witness, p => p[1] == 0x80 && Actor(p) == previousId);
            Check.True(!server.Handlers.Combat.World.Npcs.Single().Observers.Contains(previousId));
            await using var reconnect = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await reconnect.ConnectAsync(clientId: 203);
            await Phase4dGatewayNetworkTests.EnterWorldAsync(reconnect, "field1", 101001);
            var restored = await Until(reconnect, p => p[1] == 0xB4 && Actor(p) == Actor(fresh));
            Check.True(restored.SequenceEqual(fresh));
            var rejoin = await Until(witness, p => p[1] == 0xB4);
            Check.True(Actor(rejoin) != previousId);
            await reconnect.CloseAsync();
            await witness.CloseAsync();
        }
        finally
        {
            saveDir.Delete(recursive: true);
        }
    }

    [Test]
    static void stage4_career_buff_cancel_dot_scene_transfer_and_event_notice()
    {
        RunStage4TestAsync().GetAwaiter().GetResult();
    }

    static async Task RunStage4TestAsync()
    {
        var saveDir = Directory.CreateTempSubdirectory("xx-m6-stage4-");
        try
        {
            var mbDir = Directory.CreateDirectory(Path.Combine(saveDir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mbDir.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            var dynDir = Directory.CreateDirectory(Path.Combine(saveDir.FullName, "dynamicmb"));
            File.WriteAllBytes(Path.Combine(dynDir.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            Directory.CreateDirectory(Path.Combine(saveDir.FullName, "script"));

            using var res = new WorldResources(saveDir.FullName, ["mb", "dynamicmb", "script"]);
            var snapshot = WorldResourceSnapshot.Load(res);
            using var sceneService = new XunXian.Runtime.Scenes.ResidentSceneService(snapshot);
            var gameplay = new XunXian.Runtime.Scenes.GameplayRuntime(sceneService);

            var scenes = new Dictionary<(ushort, byte), SavedScene>();
            SavedScene Resolve(ushort sid, byte gzs)
            {
                if (!scenes.TryGetValue((sid, gzs), out var s))
                {
                    s = sceneService.GetOrCreateSavedScene(Path.Combine(saveDir.FullName, $"scene-{sid}-{gzs}"), new SceneTemplate(sid, gzs, 60), 1);
                    scenes[(sid, gzs)] = s;
                }
                return s;
            }

            var plane = new OfflineControlPlane(saveDir.FullName);
            GatewayCharacters.Seed(plane, "stage4u", 101001);
            using var game = new OnlineGame(plane, scenes: Resolve, gameplay: gameplay);
            var server = new NativeGatewayServer(game);
            GatewayCharacters.Learn(plane, 101001, 4028);
            server.Handlers.Combat.ConfigureSkills(new GatewaySkillFixture());

            await using var host = new NativeGatewayHost(server);
            host.Start();

            await using var client = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await client.ConnectAsync(clientId: 401);
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsLoginReq("stage4u", "pw"));
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3));
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3));
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq());
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3));
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3));
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsSelectCharReq(101001));
            _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3));
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsStartGameReq());
            int tid = NativeAppCodecs.DecodeGmsStartVerify((await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3))).Payload);
            await client.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsConfirmStartReq(tid));
            for (int i = 0; i < 4; i++) _ = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(3));

            // 1. Cast buff 4028 -> 0x71 0x8F add group 6002, then cancel 0x29 0x23 -> 0x71 0x8F remove
            var castBuff = new byte[52];
            castBuff[0] = 0x4A; castBuff[1] = 0x02;
            BinaryPrimitives.WriteUInt16LittleEndian(castBuff.AsSpan(2, 2), 4028);
            await client.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, castBuff);
            byte[]? buffAdd = null;
            for (int i = 0; i < 5; i++)
            {
                var (_, pkt) = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(2));
                if (pkt[1] == 0x8F && pkt[4] == 0) { buffAdd = pkt; break; }
            }
            Check.True(buffAdd != null);
            Check.Equal((ushort)6002, BinaryPrimitives.ReadUInt16LittleEndian(buffAdd!.AsSpan(5, 2)));
            ushort slot = BinaryPrimitives.ReadUInt16LittleEndian(buffAdd.AsSpan(7, 2));

            var cancel = new byte[9];
            cancel[0] = 0x29; cancel[1] = 0x23;
            BinaryPrimitives.WriteUInt16LittleEndian(cancel.AsSpan(2, 2), slot);
            await client.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, cancel);
            var (_, buffRem) = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(2));
            Check.Equal((byte)0x8F, buffRem[1]);
            Check.Equal((byte)1, buffRem[4]);
            Check.Equal(slot, BinaryPrimitives.ReadUInt16LittleEndian(buffRem.AsSpan(7, 2)));

            // 2. Event notice via GameplayRuntime.QueueNotice -> 0x71 0xFF
            lock (game.SyncRoot) gameplay.QueueNotice(5100, "test", 0.0);
            var (_, noticePkt) = await client.ReceiveAppMessageAsync(TimeSpan.FromSeconds(2));
            Check.Equal((byte)0xFF, noticePkt[1]);
            Check.Equal(5100, BinaryPrimitives.ReadInt32LittleEndian(noticePkt.AsSpan(5, 4)));

            // 3. Multi-scene transfer 1 -> 133
            var session = server.Sessions.Values.Single();
            var transferDeliveries = server.Handlers.Lobby.TransferPlayerToScene(
                session, 133, new XunXian.Gameplay.Skills.Vec3F(660f, 348f, 463f), [session], 60.0);
            Check.Equal(133, session.SceneId);
            Check.True(transferDeliveries.Select(d => NativeAppCodecs.EncodeServerMessage(d.Message))
                .Any(packet => packet[1] == 0xCA && BinaryPrimitives.ReadUInt16LittleEndian(packet.AsSpan(3, 2)) == 133));
            var saved = plane.ReadSave(session.CharacterId.ToString())!;
            Check.Equal((ushort)133, (ushort)SaveDocument.Parse(saved).Scalar(28)!);
        }
        finally
        {
            saveDir.Delete(recursive: true);
        }
    }
}
