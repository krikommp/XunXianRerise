using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Persistence;
using XunXian.Protocol;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;

namespace Server;

static class OnlineInventoryTests
{
    [Test(RequiresEnvironment = "XX_MAIN_ROOT")]
    static void recovery_water_uses_one_second_before_consuming()
    {
        var dir = Directory.CreateTempSubdirectory("xx-recovery-water-");
        try
        {
            var options = new GatewayOptions("127.0.0.1", 0, dir.FullName, null,
                Environment.GetEnvironmentVariable("XX_MAIN_ROOT"), null, 60, false);
            using var plane = new OfflineControlPlane(dir.FullName);
            var save = SaveWriter.EncodePlayerSave(onlyId: 1, accountId: 1, sceneId: 1, gzsIndex: 1,
                positionXyz: [0, 0, 0]);
            save = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int>
            {
                [PlayerAttributeIds.Level] = 10,
                [PlayerAttributeIds.Health] = 50,
                [PlayerAttributeIds.Mana] = 10,
            });
            var potion = InventoryUnit.Create(47837, id: 1, position: 200, durability: 0,
                quantity: 2, bound: true, created: 0);
            save = SavedInventory.Seed(save, [potion], new Dictionary<int, int> { [1] = 2 });
            plane.WriteSave("1", save);

            using var app = new GatewayApplication(options);
            var player = new OnlinePlayer { AccountId = 1, CharacterId = 1 };
            Check.True(app.Game.Enter(player, save, 60) != null);
            player.MaxHealth = 100;
            player.MaxMana = 100;
            double start = app.Game.Time;
            var request = new WorldSkillTaskCommand(17, (ushort)player.AutoId, default, 0, default, 0, 0)
                { Argument = potion.Position };
            var started = app.Game.UseInventorySkill(player, request, 60);
            Check.Equal((ushort)25, started.Select(d => d.Message).OfType<InventoryUseAnimation>().Single().Steps);
            Check.True(started.Any(d => d.Message is SkillStart { Skill: 17 }));

            var early = app.Game.Step(start + 0.96, 60);
            Check.True(!early.Any(d => d.Message is InventoryConsumed or SkillStop));
            Check.Equal((ushort)2, SavedInventory.Read(plane.ReadSave("1")!).Units[potion.Id].Quantity);
            var finished = app.Game.Step(start + 1.04, 60);
            Check.Equal(new InventoryConsumed(47837, 1, 7),
                finished.Select(d => d.Message).OfType<InventoryConsumed>().Single());
            Check.True(finished.Any(d => d.Message is SkillStop));
            Check.Equal(100, player.CombatHealth);
            Check.Equal(100, player.CombatMana);
            Check.Equal((ushort)1, SavedInventory.Read(plane.ReadSave("1")!).Units[potion.Id].Quantity);
            Check.True(!app.Game.Step(start + 1.08, 60).Any(d => d.Message is InventoryConsumed));
        }
        finally { dir.Delete(recursive: true); }
    }

    [Test]
    static void equipment_and_stacks_keep_native_replies_and_scene_range()
    {
        var plane = new OfflineControlPlane();
        var cells = Enumerable.Repeat("", 43).ToArray();
        cells[2] = "200";
        cells[5] = "53";
        cells[34] = "8";
        cells[42] = "1";
        IReadOnlyList<string>? Row(int table, int _) => table == EquipmentRuntime.ItemTable ? cells : null;
        var handlers = new GatewayPacketHandlers(new OnlineGame(plane, tables: Row));
        using var game = handlers.Game;
        game.Lines = new([new(1, new(1, 1), "一线"), new(2, new(1, 2), "二线")], 1);

        GatewayPeerSession Enter(int id, float x, byte line = 1)
        {
            string account = $"inventory{id}";
            GatewayCharacters.Seed(plane, account, (ulong)id, x);
            var peer = new GatewayPeerSession(id)
            {
                AccountId = OfflineCharacters.AccountId(account), CharacterId = (ulong)id,
                HandshakeState = PeerHandshakeState.Established
            };
            var save = plane.ReadSave(id.ToString())!;
            if (id == 1)
            {
                save = SavedInventory.Seed(save,
                [
                    InventoryUnit.Create(1, 1, 200, 4, 1, false, 0),
                    InventoryUnit.Create(2, 2, 201, 4, 3, false, 0),
                    InventoryUnit.Create(2, 3, 202, 4, 4, false, 0),
                ], new Dictionary<int, int> { [1] = 6, [9] = 20 });
                plane.WriteSave("1", save);
            }
            Check.True(game.Enter(peer.Player, save, 5, line) != null);
            return peer;
        }

        var actor = Enter(1, 0);
        var edge = Enter(2, 5);
        GatewayPeerSession[] peers = [actor, edge, Enter(3, 5.1f), Enter(4, 0, line: 2)];
        IReadOnlyList<OutboundDelivery> Send(byte[] message) => handlers.DispatchChannel(actor, 0,
            NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteCurrentGzs, message), peers, 5);

        var bag = game.MoveInventory(actor.Player, 201, 202, 5).Single();
        Check.Equal(new InventoryRelocate(201, 202), bag.Message);
        var stacks = SavedInventory.Read(plane.ReadSave("1")!).Units;
        Check.True(!stacks.ContainsKey(2));
        Check.Equal((ushort)7, stacks[3].Quantity);

        var equip = Send([0x29, 0x0a, 0xc8, 0, 9, 0, 0, 0, 0]);
        Check.True(equip.Select(x => x.Target).SequenceEqual(new[] { actor, actor, edge }));
        Check.True(NativeAppCodecs.EncodeForClient(equip[0].Message, 0, false)
            .SequenceEqual(new byte[] { 0x71, 0xcc, 3, 0xc8, 0, 8, 7 }));
        Check.Equal(new EquipmentAppearanceChanged((ushort)actor.AutoId, 0, 53), equip[1].Message);
        Check.True(SavedInventory.Read(plane.ReadSave("1")!).Units[1].Bound);

        var toggle = Send([0x29, 0x2c, 0, 0, 42, 0, 0, 0, 0]);
        Check.True(toggle.Select(x => x.Target).SequenceEqual(new[] { actor, actor, edge }));
        Check.Equal(new PlayerBitFlag(42, true), toggle[0].Message);
        Check.Equal(equip[1].Message, toggle[1].Message);

        var unequip = game.MoveInventory(actor.Player, 1800, 200, 5);
        Check.Equal(new InventoryRelocate(1800, 200), unequip[0].Message);
        Check.Equal((ushort)0, actor.Player.VisibleEquipment[0]);
        Check.Equal((ushort)200, SavedInventory.Read(plane.ReadSave("1")!).Units[1].Position);

        var rightClick = Send([0x29, 0x0b, 0xc8, 0, 0, 0, 0, 0, 0]);
        Check.Equal(new InventoryUnlock(200), rightClick[0].Message);
        Check.Equal(new InventoryRelocate(200, 1800), rightClick[1].Message);
        Check.Equal((ushort)1800, SavedInventory.Read(plane.ReadSave("1")!).Units[1].Position);

        var afterEquip = plane.ReadSave("1")!;
        plane.WriteSave("1", SaveDelta.Append(afterEquip, SaveWriter.Array(17, new Dictionary<int, int> { [1] = 3 }, 'B')));
        byte[] drag = [0x29, 0x0a, 8, 7, 202, 0, 0, 0, 0];
        var redirected = Send(drag);
        Check.Equal(new InventoryRelocate(1800, 200), redirected[0].Message);
        var remaining = SavedInventory.Read(plane.ReadSave("1")!).Units;
        Check.Equal((ushort)200, remaining[1].Position);
        Check.Equal((ushort)202, remaining[3].Position);
        Check.Equal((ushort)7, remaining[3].Quantity);

        var full = SaveDelta.Append(afterEquip, SaveWriter.Array(17, new Dictionary<int, int> { [1] = 3 }, 'B'));
        full = SavedInventory.Update(full, [], added: [InventoryUnit.Create(2, 4, 200, 4, 3, false, 0),
            InventoryUnit.Create(2, 5, 201, 4, 3, false, 0)]);
        plane.WriteSave("1", full);
        Check.True(Send(drag).Select(reply => reply.Message)
            .SequenceEqual(new ServerMessage[] { new InventoryUnlock(1800), new InventoryUnlock(202) }));
        Check.True(full.SequenceEqual(plane.ReadSave("1")!));
    }

    [Test(RequiresEnvironment = "XX_MAIN_ROOT")]
    static void gateway_dpk_opens_starter_gift_and_rolls_back_if_rewards_do_not_fit()
    {
        var dir = Directory.CreateTempSubdirectory("xx-online-gift-");
        try
        {
            var options = new GatewayOptions("127.0.0.1", 0, dir.FullName, null,
                Environment.GetEnvironmentVariable("XX_MAIN_ROOT"), null, 60, false);
            using var plane = new OfflineControlPlane(dir.FullName);
            var save = SaveWriter.EncodePlayerSave(onlyId: 1, accountId: 1, sceneId: 1, gzsIndex: 1,
                positionXyz: [0, 0, 0]);
            save = SaveDelta.Append(save, SaveWriter.Array(10, new Dictionary<int, int> { [1] = 2, [7] = 100 }));
            var gift = InventoryUnit.Create(11855, id: 1, position: 200, durability: 0,
                quantity: 1, bound: true, created: 0);
            save = SavedInventory.Seed(save, [gift], new Dictionary<int, int> { [1] = 2 });
            plane.WriteSave("1", save);

            byte[] committed;
            using (var app = new GatewayApplication(options))
            {
                var peer = new GatewayPeerSession(1) { AccountId = 1, CharacterId = 1 };
                Check.True(app.Game.Enter(peer.Player, save, 60) != null);
                var handlers = new GatewayPacketHandlers(app.Game);
                IReadOnlyList<OutboundDelivery> Send(byte target = 0, byte argument = 0) =>
                    handlers.DispatchChannel(peer, 0, NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteCurrentGzs,
                        [0x29, 0x0b, 0xc8, 0, target, 0, 0, 0, argument]), [peer]);

                Check.Equal(new InventoryUnlock(200), Send().Single().Message);
                save = SavedPlayerState.UpdateAttributes(save, new Dictionary<int, int> { [1] = 3 });
                plane.WriteSave("1", save);
                Check.Equal(new InventoryUnlock(200), Send(target: 1).Single().Message);
                Check.Equal(new InventoryUnlock(200), Send(argument: 1).Single().Message);
                var start = Send();
                Check.True(NativeAppCodecs.EncodeForClient(start[0].Message, 0, true)
                    .SequenceEqual(new byte[] { 0x70, 0xCB, 3, 33, 0, 50, 0 }));
                Check.Equal(new InventoryUnlock(200), start[1].Message);
                double tick = app.Game.Time + 2.04;
                var full = app.Game.Step(tick, 60);
                Check.True(!full.Any(reply => reply.Message is InventoryAdd or InventoryConsumed));
                Check.True(save.SequenceEqual(plane.ReadSave("1")!));

                save = SaveDelta.Append(save, SaveWriter.Array(17, new Dictionary<int, int> { [1] = 6 }, 'B'));
                plane.WriteSave("1", save);
                Check.Equal(new InventoryUseAnimation(33, 50), Send()[0].Message);
                var opened = app.Game.Step(tick + 2.04, 60);
                Check.True(opened.Select(reply => reply.Message).OfType<InventoryAdd>()
                    .Select(message => (message.Unit.Template, message.Unit.Quantity))
                    .SequenceEqual(new (ushort, ushort)[] { (11830, 1), (11854, 1), (47837, 2), (12076, 1), (12217, 1) }));
                Check.Equal(new InventoryConsumed(11855, 1, 7),
                    opened.Select(reply => reply.Message).OfType<InventoryConsumed>().Single());
                committed = plane.ReadSave("1")!;
                Check.True(!SavedInventory.Read(committed).Units.ContainsKey(gift.Id));
                Check.Equal(new InventoryUnlock(200), Send().Single().Message);
            }

            using var reopened = new GatewayApplication(options);
            var restored = plane.ReadSave("1")!;
            Check.True(reopened.Game.Enter(new OnlinePlayer { AccountId = 1, CharacterId = 1 }, restored, 60) != null);
            Check.True(committed.SequenceEqual(plane.ReadSave("1")!));
        }
        finally { dir.Delete(recursive: true); }
    }
}
