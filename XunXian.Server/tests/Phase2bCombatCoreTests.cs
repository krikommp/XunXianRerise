using System.Text;
using XunXian.Gameplay.Combat;
using XunXian.Gateway.Handlers;
using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;
using XunXian.Protocol;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Runtime.Combat;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Inventory;
using XunXian.Runtime.Scenes;

namespace Server;

static class Phase2bCombatCoreTests
{
    static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void rust_combat_state_queue_serial_threat_and_finish_at()
    {
        var queue = new ImpactQueue<string>();
        queue.Add(new ImpactKey(2.0, 10, 100, 1), "second");
        queue.Add(new ImpactKey(1.0, 20, 100, 1), "first");
        queue.Add(new ImpactKey(2.0, 5, 100, 1), "tie-lower-target");
        Check.Equal("first", queue.PopFirst());
        Check.Equal("tie-lower-target", queue.PopFirst());
        Check.Equal("second", queue.PopFirst());

        var (idx, due, ready) = CombatRules.NextField([10.5, 9.0, 12.0], now: 9.0, before: 9.5, epsilon: 1e-8);
        Check.Equal(1, idx);
        Check.Equal(9.0, due);
        Check.True(ready);

        var occupied = new HashSet<int> { 1, 2 };
        var (cursor, chosen) = CombatRules.NextSerial(0, occupied);
        Check.Equal(3, cursor);
        Check.Equal(3, chosen!.Value);

        Check.Equal(150L, CombatRules.PercentageHate(100, 50));

        var threats = new Dictionary<int, long>();
        CombatRules.ChangeThreat(threats, 1, 100, percentage: false, scenePlayers: true);
        CombatRules.ChangeThreat(threats, 2, 250, percentage: false, scenePlayers: true);
        var (target, locked) = CombatRules.SelectThreat(threats, taunt: 1, tauntExpiresAt: 15.0, now: 10.0);
        Check.Equal(1, target);
        Check.True(locked);

        var (topTarget, stillLocked) = CombatRules.SelectThreat(threats, taunt: 1, tauntExpiresAt: 15.0, now: 20.0);
        Check.Equal(2, topTarget);
        Check.True(!stillLocked);

        Check.Equal(12.5, CombatRules.FinishAt(10.0, contactEnd: null, start: 8.0, recovery: 5.0, skip: 0.5, impact: null)!.Value);
    }

    [Test]
    static void combat_effects_modifiers_shields_resistance_and_cleanse()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase2b-eff-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");

            var ctx = new CombatEffectContext(main.Manager) { SpeedFloor = -8000 };
            ctx.EffectsByGroup[101] = new CombatEffectSpec(
                101, 10, 1, 10,
                new Dictionary<(int, int), int> { [(1, 28)] = -3000, [(1, 31)] = 2000 },
                new HashSet<int>());
            ctx.EffectsByGroup[102] = new CombatEffectSpec(
                102, 20, 9, 10,
                new Dictionary<(int, int), int> { [(0, 31)] = 5 },
                new HashSet<int>());

            var active = new Dictionary<int, (int Serial, double Deadline)>
            {
                [101] = (1, 20.0),
                [102] = (2, 20.0),
            };

            Check.Equal(0.7, CombatEffectMath.MovementFactor(ctx, active, now: 10.0));
            Check.Equal(18, CombatEffectMath.AdjustedManaCost(ctx, active.Keys, 10));

            int resisted = CombatEffectMath.ResistedSeconds(10, strength: 10, resistance: 50, level: 20, _ => 10);
            Check.True(resisted < 10 && resisted >= 2);

            int removed = CombatEffectMath.CleanseEffects(ctx, active);
            Check.Equal(1, removed);
            Check.True(!active.ContainsKey(101));
            Check.True(active.ContainsKey(102));

            var shield = new ShieldBalance(100);
            Check.Equal(0, shield.AbsorbPrimary(60));
            Check.Equal(20, shield.Absorb(60));
            Check.True(shield.Broken);
            Check.Equal(0, shield.Remaining);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void item_use_runtime_begins_and_finishes_experience_item()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase2b-item-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes(
                "h\n" +
                "lvl\t32\tlvl\t0\t1\t0\t0*3*4\n" +
                "item\t41\titem\t0\t1\t0\t0*3*4\n" +
                "use\t43\tuse\t0\t1\t0\t0*3*4\n" +
                "anim\t63\tanim\t0\t1\t0\t0*3*4\n"));

            File.WriteAllBytes(Path.Combine(mb.FullName, "lvl.txt"), Gb18030.GetBytes("h\n1\t800\t0\t1000\n"));
            var itemCols = new string[43];
            Array.Fill(itemCols, "");
            itemCols[0] = "5001";
            itemCols[11] = "1";
            itemCols[30] = "9001";
            itemCols[42] = "0";
            File.WriteAllBytes(Path.Combine(mb.FullName, "item.txt"), Gb18030.GetBytes("h\n" + string.Join("\t", itemCols) + "\n"));

            var useCols = new string[20];
            Array.Fill(useCols, "");
            useCols[0] = "9001";
            useCols[1] = "27";
            useCols[2] = "500";
            useCols[10] = "0";
            useCols[11] = "1";
            useCols[12] = "33";
            File.WriteAllBytes(Path.Combine(mb.FullName, "use.txt"), Gb18030.GetBytes("h\n" + string.Join("\t", useCols) + "\n"));

            File.WriteAllBytes(Path.Combine(mb.FullName, "anim.txt"), Gb18030.GetBytes("h\n33\t0\t0\t0\t0\t0\t77\n"));
            var catalog = ResourceCatalog.Read(mb.FullName);
            var runtime = new ItemUseRuntime(catalog, catalog.OpenTableManager([32, 41, 43, 63]));

            // Build a minimal v11 save with capacity[1]=10, level[1]=1, exp[41]=100, and item 5001 at pos 200
            var unit = InventoryUnit.Create(5001, id: 12345UL, position: 200, durability: 0, quantity: 2, bound: false, created: 0);
            var blob = SaveWriter.EncodePlayerSave(onlyId: 1, accountId: 1, sceneId: 1, gzsIndex: 1);
            blob = SaveDelta.Append(blob, SaveWriter.Array(17, new Dictionary<int, int> { [1] = 10 }, 'B'));
            blob = SaveDelta.Append(blob, SaveWriter.Array(10, new Dictionary<int, int> { [1] = 1, [7] = 100, [41] = 100 }));
            blob = SavedInventory.Update(blob, [], added: [unit]);

            var pending = runtime.Begin(blob, 200, sceneId: 1);
            Check.True(pending != null);
            Check.Equal((ushort)5001, pending!.Template);
            Check.Equal(500, pending.ExperienceGrant);
            Check.Equal(77, pending.ActingSkill);

            var finished = runtime.Finish(blob, pending, sceneId: 1, now: 1000);
            Check.True(finished != null);
            var attrsAfter = SaveDocument.Parse(finished!.SaveBlob).Cells(10);
            Check.Equal(600, attrsAfter[41]);
            var (unitsAfter, _) = SavedInventory.Read(finished.SaveBlob);
            Check.Equal((ushort)1, unitsAfter[12345UL].Quantity);

            var saves = dir.CreateSubdirectory("saves");
            using var plane = new OfflineControlPlane(saves.FullName);
            double time = 0;
            var handlers = new GatewayPacketHandlers(new OnlineGame(plane, now: () => time, itemUse: runtime));
            using var game = handlers.Game;
            var peer = new GatewayPeerSession(1) { AccountId = 1, CharacterId = 1 };
            plane.WriteSave("1", blob);
            Check.True(game.Enter(peer.Player, blob, 60) != null);
            byte[] use = [0x29, 0x0b, 0xc8, 0, 0, 0, 0, 0, 0];
            IReadOnlyList<OutboundDelivery> Send() => handlers.DispatchChannel(peer, 0,
                NativeAppCodecs.WrapClientRoute(NativeAppCodecs.RouteCurrentGzs, use), [peer]);

            var blocked = saves.CreateSubdirectory("1.tmp");
            byte[] unlock = [0x71, 0xcc, 0x0b, 0xc8, 0, 0xff];
            var started = Send();
            Check.Equal(new InventoryUseAnimation(33, 25), started[0].Message);
            Check.True(NativeAppCodecs.EncodeForClient(started[1].Message, 0, false).SequenceEqual(unlock));
            Check.True(NativeAppCodecs.EncodeForClient(Send().Single().Message, 0, false).SequenceEqual(unlock));
            Check.True(!game.Step(time = 0.96, 60).Any(reply => reply.Message is InventoryConsumed));
            Check.Equal(new InventoryUseAnimation(33, 2), game.Step(time = 1, 60).Last().Message);
            Check.True(blob.SequenceEqual(plane.ReadSave("1")!));
            blocked.Delete();

            Check.Equal(new InventoryUseAnimation(33, 25), Send()[0].Message);
            var replies = game.Step(time = 2, 60);
            var types = replies.Select(reply => reply.Message.GetType()).ToArray();
            Check.True(types.Contains(typeof(PlayerAttribute)));
            Check.True(types.Contains(typeof(LegacyPlayerAttribute)));
            Check.True(types.Contains(typeof(InventoryQuantity)));
            Check.True(types.Contains(typeof(InventoryConsumed)));
            Check.True(types.Contains(typeof(InventoryUseAnimation)));
            Check.True(plane.ReadSave("1")!.SequenceEqual(finished.SaveBlob));
            Check.Equal(new InventoryUnlock(201), game.UseInventoryItem(peer.Player, 201).Single().Message);
            Check.True(!game.Step(time = 3, 60).Any(reply => reply.Message is InventoryConsumed));
            Check.True(plane.ReadSave("1")!.SequenceEqual(finished.SaveBlob));
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void combat_effects_dispel_table_recovery_and_vital_loss()
    {
        Check.True(CombatEffectMath.DispellableDebuffs.SetEquals([1, 2, 3, 4, 5, 6, 7]));
        Check.True(CombatEffectMath.DispellableBuffs.SetEquals([11, 12, 13, 14, 15, 16, 17]));

        var buffDispel = StateDispel.Compile(null, ["1", "", "", "", "", "2", "0"], 2);
        Check.True(buffDispel.Categories.SetEquals([11, 12, 13, 14, 15, 16, 17]));
        var debuffDispel = StateDispel.Compile(null, ["2", "", "", "", "", "2", "1"], 2);
        Check.True(debuffDispel.Categories.SetEquals([1, 2, 3, 4, 5, 6, 7]));

        // f32 rounding before int truncation (matches Python int(as_f32(maximum * amount / 100)))
        Check.Equal(1000000, CombatEffectMath.StateRecovery(99999999, 1, percent: true));
        Check.Equal(16777216, CombatEffectMath.StateRecovery(16777217, 100, percent: true));
        Check.Equal(25, CombatEffectMath.StateRecovery(100, 25, percent: false));

        var dir = Directory.CreateTempSubdirectory("xx-phase2b-dispel-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes(
                "h\n" +
                "trait\t203\ttrait\t0\t1\t0\t0*3*4\n" +
                "group\t205\tgroup\t0\t1\t0\t0*3*4\n"));

            string MakeTrait(int id, params (int Col, string Val)[] cols)
            {
                var c = new string[32];
                Array.Fill(c, "0");
                c[0] = id.ToString();
                c[1] = id.ToString();
                foreach (var (col, val) in cols) c[col] = val;
                return string.Join("\t", c);
            }

            File.WriteAllBytes(Path.Combine(mb.FullName, "trait.txt"), Gb18030.GetBytes(
                "h\n" +
                MakeTrait(1, (30, "1")) + "\n" +
                MakeTrait(2, (7, "1")) + "\n" +
                MakeTrait(3, (7, "1"), (8, "1"), (6, "1")) + "\n" +
                MakeTrait(4, (26, "1")) + "\n" +
                MakeTrait(5, (17, "-1")) + "\n" +
                MakeTrait(6, (9, "1")) + "\n" +
                MakeTrait(7, (7, "1"), (8, "1"), (13, "1")) + "\n"));

            string MakeGroup(int id, int category)
            {
                var c = new string[10];
                Array.Fill(c, "0");
                c[0] = id.ToString();
                c[1] = id.ToString();
                c[4] = category.ToString();
                return string.Join("\t", c);
            }

            File.WriteAllBytes(Path.Combine(mb.FullName, "group.txt"), Gb18030.GetBytes(
                "h\n" +
                MakeGroup(501, 7) + "\n" +
                MakeGroup(502, 9) + "\n" +
                MakeGroup(503, 12) + "\n"));

            var catalog = ResourceCatalog.Read(mb.FullName);
            var manager = catalog.OpenTableManager([203, 205]);
            var ctx = new CombatEffectContext(manager);
            // EffectsByGroup is empty; CleanseEffects reads table 205 column 4.
            var active = new Dictionary<int, (int Serial, double Deadline)>
            {
                [501] = (1, 100.0),
                [502] = (2, 100.0),
                [503] = (3, 100.0),
                [504] = (4, 100.0),
            };
            // Fallback for 504 not in table 205:
            ctx.EffectsByGroup[504] = new CombatEffectSpec(504, 1, 6, 10, new Dictionary<(int, int), int>(), new HashSet<int>());
            // Table 205 overrides stale EffectsByGroup for 502 (table says 9, spec says 1):
            ctx.EffectsByGroup[502] = new CombatEffectSpec(502, 2, 1, 10, new Dictionary<(int, int), int>(), new HashSet<int>());

            int removedDebuffs = CombatEffectMath.CleanseEffects(ctx, active);
            Check.Equal(2, removedDebuffs);
            Check.True(!active.ContainsKey(501) && !active.ContainsKey(504));
            Check.True(active.ContainsKey(502) && active.ContainsKey(503));

            int removedBuffs = buffDispel.Apply(ctx, active);
            Check.Equal(1, removedBuffs);
            Check.True(!active.ContainsKey(503) && active.ContainsKey(502));

            StateDataRow MakeChild(int traitId, string mod = "", string mode = "0", string col4 = "0")
            {
                var c = new string[18];
                Array.Fill(c, "0");
                c[0] = "900";
                c[1] = "900";
                c[3] = traitId.ToString();
                c[4] = col4;
                c[8] = mod;
                c[10] = "2";
                c[12] = mode;
                c[13] = "-50";
                return new StateDataRow(new LoadedTableRow("900", 900, c));
            }

            static void ExpectThrows(Action action)
            {
                try { action(); }
                catch (InvalidOperationException) { return; }
                throw new InvalidOperationException("expected InvalidOperationException");
            }

            var normal = VitalLoss.Read(MakeChild(1), manager);
            Check.True(!normal.Control && normal.Health == 50 && normal.IntervalSeconds == 2);
            var control = VitalLoss.Read(MakeChild(3), manager);
            Check.True(control.Control);
            var slow = VitalLoss.Read(MakeChild(4, mod: "1*28*-3000"), manager);
            Check.True(!slow.Control);
            var exclusion = VitalLoss.Read(MakeChild(5), manager);
            Check.True(!exclusion.Control);

            ExpectThrows(() => VitalLoss.Read(MakeChild(2), manager)); // base[7] without base[8]
            ExpectThrows(() => VitalLoss.Read(MakeChild(6), manager)); // base[9] without base[7] && base[8]
            ExpectThrows(() => VitalLoss.Read(MakeChild(4, mod: "1*28*3000"), manager)); // positive speed, not slow
            ExpectThrows(() => VitalLoss.Read(MakeChild(7), manager)); // unsupported trait col 13
            ExpectThrows(() => VitalLoss.Read(MakeChild(0, mode: "2"), manager)); // invalid mode col 12
            ExpectThrows(() => VitalLoss.Read(MakeChild(0, col4: "9"), manager)); // unsupported child col 4
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
