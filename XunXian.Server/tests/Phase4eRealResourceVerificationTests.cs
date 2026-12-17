using System.Buffers.Binary;
using XunXian.Gameplay.Skills;
using XunXian.Gateway.Server;
using XunXian.Gateway.Transport;
using XunXian.Resources.Tables;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class Phase4eRealResourceVerificationTests
{
    [Test(RequiresEnvironment = "XX_MAIN_ROOT")]
    static void real_dpk_loads_typed_tables_and_skill_catalog()
    {
        var root = Environment.GetEnvironmentVariable("XX_MAIN_ROOT")!;
        var catalog = ResourceCatalog.Read(root);
        var manager = catalog.OpenTableManager([
            KnownTableIds.Item,
            KnownTableIds.ItemUse,
            KnownTableIds.NpcTemplate,
            KnownTableIds.NpcFight,
            196, 197, 198,
            KnownTableIds.StateTrait,
            KnownTableIds.StateData,
            KnownTableIds.StateGroup,
            KnownTableIds.StateBinding,
        ]);

        var itemTable = manager.Table(KnownTableIds.Item);
        Check.True(itemTable.ByKey.Count > 100);
        int firstItemKey = itemTable.ByKey.Keys.OrderBy(k => k).First();
        var itemRow = ItemTableRow.Read(manager, firstItemKey);
        Check.True(itemRow.Row.Cells.Length > 30);

        var npcTable = manager.Table(KnownTableIds.NpcTemplate);
        Check.True(npcTable.ByKey.Count > 100);
        int firstNpcKey = npcTable.ByKey.Keys.OrderBy(k => k).First();
        var npcRow = NpcTemplateRow.Read(manager, firstNpcKey);
        Check.True(!string.IsNullOrWhiteSpace(npcRow.Name));

        var skillTable = manager.Table(196);
        var methodTable = manager.Table(197);
        var eventTable = manager.Table(198);
        Check.True(skillTable.ByKey.Count > 50);
        var skillCatalog = new SkillCatalog(manager);
        int validSkillKey = skillTable.ByKey.Keys.OrderBy(k => k).First(k =>
        {
            var mIds = SkillGroupRow.Read(manager, 196, k).MethodIds;
            return mIds.Length > 0 && mIds.All(m => methodTable.ByKey.ContainsKey(m)
                && TableReader.ParseIntArray(methodTable.Row(m).Cells[2]).All(e => eventTable.ByKey.ContainsKey(e)));
        });
        var skillDef = skillCatalog[196, validSkillKey];
        Check.True(skillDef.Methods.Count > 0);
    }

    [Test(RequiresEnvironment = "XX_MAIN_ROOT")]
    static void real_dpk_skill_cast_over_udp_gateway_with_saved_scene()
    {
        var root = Environment.GetEnvironmentVariable("XX_MAIN_ROOT")!;
        var catalog = ResourceCatalog.Read(root);
        var manager = catalog.OpenTableManager([196, 197, 198, 204, 205, 206, 209, .. MethodUnitIndex.MethodUnitInputs]);
        var rules = new OnlineSkillRules(catalog, manager);
        var skillId = manager.Table(196).ByKey.Keys.Order().First(id =>
        {
            try
            {
                var program = rules.Compile(id, 1, new HashSet<int>(), false, _ => 0);
                return !program.RequiresTarget && program.WeaponFlags == 0 && program.Effects.All(e => e is CastState);
            }
            catch (Exception ex) when (ex is InvalidOperationException or InvalidDataException or KeyNotFoundException or FormatException or OverflowException) { return false; }
        });
        RunCastTestAsync(rules, (ushort)skillId).GetAwaiter().GetResult();
    }

    static async Task RunCastTestAsync(OnlineSkillRules rules, ushort skillId)
    {
        var saveDir = Directory.CreateTempSubdirectory("xx-phase4e-dpk-");
        try
        {
            var plane = new OfflineControlPlane(saveDir.FullName);
            GatewayCharacters.Seed(plane, "cast01", 201001);
            GatewayCharacters.Seed(plane, "cast02", 201002);
            using var scene = new SavedScene(Path.Combine(saveDir.FullName, "scene"), new SceneTemplate(1, 1, 60), 1);
            GatewayCharacters.Learn(plane, 201001, skillId);
            using var game = new OnlineGame(plane, scenes: (_, _) => scene);
            var server = new NativeGatewayServer(game);
            server.Handlers.Combat.ConfigureSkills(rules);
            await using var host = new NativeGatewayHost(server, host: "127.0.0.1", port: 0)
            {
                SightRadius = 60.0,
            };
            host.Start();

            await using var c1 = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await using var c2 = new NativeGatewayClient("127.0.0.1", host.BoundPort);
            await c1.ConnectAsync(1);
            await c2.ConnectAsync(2);

            static async Task EnterAsync(NativeGatewayClient c, string acct, ulong cid)
            {
                var t = TimeSpan.FromSeconds(3);
                await c.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsLoginReq(acct, "pw123"));
                _ = await c.ReceiveAppMessageAsync(t);
                _ = await c.ReceiveAppMessageAsync(t);
                await c.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsCharInfoReq());
                _ = await c.ReceiveAppMessageAsync(t);
                _ = await c.ReceiveAppMessageAsync(t);
                await c.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsSelectCharReq((long)cid));
                _ = await c.ReceiveAppMessageAsync(t);
                await c.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsStartGameReq());
                var (_, v) = await c.ReceiveAppMessageAsync(t);
                await c.SendRoutedAsync(NativeAppCodecs.RouteGms, NativeAppCodecs.EncodeGmsConfirmStartReq(NativeAppCodecs.DecodeGmsStartVerify(v)));
                _ = await c.ReceiveAppMessageAsync(t);
                _ = await c.ReceiveAppMessageAsync(t);
                _ = await c.ReceiveAppMessageAsync(t);
                _ = await c.ReceiveAppMessageAsync(t);
            }

            await EnterAsync(c1, "cast01", 201001);
            await EnterAsync(c2, "cast02", 201002);
            var timeout = TimeSpan.FromSeconds(3);
            _ = await c1.ReceiveAppMessageAsync(timeout); // c2 create
            _ = await c2.ReceiveAppMessageAsync(timeout); // c1 create

            // Build 52-byte 0x4A 0x02 skill cast packet
            var castReq = new byte[52];
            castReq[0] = 0x4A; castReq[1] = 0x02;
            BinaryPrimitives.WriteUInt16LittleEndian(castReq.AsSpan(2, 2), skillId);
            BinaryPrimitives.WriteUInt16LittleEndian(castReq.AsSpan(4, 2), 0);
            BinaryPrimitives.WriteSingleLittleEndian(castReq.AsSpan(8, 4), 5.0f);
            BinaryPrimitives.WriteSingleLittleEndian(castReq.AsSpan(16, 4), 5.0f);
            BinaryPrimitives.WriteUInt64LittleEndian(castReq.AsSpan(20, 8), 1UL);
            BinaryPrimitives.WriteUInt64LittleEndian(castReq.AsSpan(40, 8), 1UL);
            BinaryPrimitives.WriteUInt32LittleEndian(castReq.AsSpan(48, 4), 123);

            await c1.SendRoutedAsync(NativeAppCodecs.RouteCurrentGzs, castReq);
            var (_, c1Cast) = await c1.ReceiveAppMessageAsync(timeout);
            var (_, c2Cast) = await c2.ReceiveAppMessageAsync(timeout);
            Check.Equal((byte)0x71, c1Cast[0]);
            Check.Equal((byte)0x88, c1Cast[1]);
            Check.Equal(skillId, BinaryPrimitives.ReadUInt16LittleEndian(c1Cast.AsSpan(4, 2)));
            Check.Equal((byte)0x71, c2Cast[0]);
            Check.Equal((byte)0x88, c2Cast[1]);
            Check.Equal(skillId, BinaryPrimitives.ReadUInt16LittleEndian(c2Cast.AsSpan(4, 2)));
        }
        finally
        {
            saveDir.Delete(recursive: true);
        }
    }
}
