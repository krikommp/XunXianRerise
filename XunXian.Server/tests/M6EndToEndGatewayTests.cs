using System.Buffers.Binary;
using System.Text;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Server;
using XunXian.Gateway.Transport;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;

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
            var mbDir = Directory.CreateDirectory(Path.Combine(saveDir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mbDir.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            using var res = new WorldResources(saveDir.FullName, ["mb"]);
            var tableSet = TableSet.Load(res, "mb");

            SkillCatalog? skills = null;
            var mainRoot = Environment.GetEnvironmentVariable("XX_MAIN_ROOT");
            if (!string.IsNullOrEmpty(mainRoot) && File.Exists(mainRoot))
            {
                var realManager = ResourceCatalog.Read(mainRoot).OpenTableManager([
                    196, 197, 198, KnownTableIds.GlobalSetting,
                ]);
                skills = new SkillCatalog(realManager);
            }

            var combatEngine = new TrialCombatEngine(tableSet.Manager);
            combatEngine.Skills[2045] = new TrialSkill(
                SkillId: 2045,
                CooldownSeconds: 2,
                RangeMetres: 15f,
                BaseAmount: 120,
                ResourceCost: 30,
                DamageKind: 1,
                CostAtSeconds: 0.1,
                HitAtSeconds: 0.2,
                RecoverySeconds: 0.4,
                TotalSeconds: 0.6);

            var plane = new OfflineControlPlane(saveDir.FullName);
            using var scene = new SavedScene(Path.Combine(saveDir.FullName, "scene"), new SceneTemplate(1, 1, 30), 1);
            var server = new NativeGatewayServer(plane, scene, skills, combatEngine);

            await using var host = new NativeGatewayHost(server, gameplay: null, host: "127.0.0.1", port: 0)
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

            // Cast skill 2045 from c1 targeting c2
            var skillBody = new byte[52];
            skillBody[0] = 0x4A;
            skillBody[1] = 0x02;
            BinaryPrimitives.WriteUInt16LittleEndian(skillBody.AsSpan(2, 2), 2045);
            BinaryPrimitives.WriteUInt16LittleEndian(skillBody.AsSpan(4, 2), c2AutoId);
            BinaryPrimitives.WriteUInt32LittleEndian(skillBody.AsSpan(6, 4), 100u);
            await c1.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, skillBody);

            // c1 receives MP update (470), SkillStart, and target HP update (880)
            var (_, mpPkt) = await c1.ReceiveAppMessageAsync(timeout);
            var (_, castSelfPkt) = await c1.ReceiveAppMessageAsync(timeout);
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

            // Quest update over UDP (0x4A 0x11): quest 501 -> status 2
            var questBody = new byte[10];
            questBody[0] = 0x4A;
            questBody[1] = 0x11;
            BinaryPrimitives.WriteInt32LittleEndian(questBody.AsSpan(2, 4), 501);
            BinaryPrimitives.WriteInt32LittleEndian(questBody.AsSpan(6, 4), 2);
            await c1.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, questBody);
            var (_, questAck) = await c1.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0xB6, questAck[1]);
            Check.Equal(2, BinaryPrimitives.ReadInt32LittleEndian(questAck.AsSpan(4, 4)));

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
}
