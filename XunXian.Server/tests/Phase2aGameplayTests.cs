using XunXian.Gateway.Transport;
using XunXian.Protocol;
using System.Text;
using XunXian.Gameplay.Inventory;
using XunXian.Gameplay.Skills;
using XunXian.Gameplay.Social;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.World;

namespace Server;

static class Phase2aGameplayTests
{
    private static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void item_category_and_starter_inventory_build_plan()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase2a-inv-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes(
                "hdr\n" +
                "box\t39\tboxes\t0\t1\t0\t0*0*0*0\n" +
                "item\t41\titems\t0\t1\t0\t0*3*0*0\n" +
                "model\t141\tmodels\t0\t1\t0\t" + string.Join('*', Enumerable.Repeat("0", 24)) + "*4\n" +
                "career\t153\tcareers\t0\t1\t0\t0*3*0*0*0*0*0*0*0*0*0*0*4*4*4*0*0\n"));

            var boxesSb = new StringBuilder("h\n");
            for (int b = 1; b <= 10; b++) boxesSb.Append($"{b}\t0\t0\t{(b == 1 ? 10 : 6)}\n");
            File.WriteAllBytes(Path.Combine(mb.FullName, "boxes.txt"), Gb18030.GetBytes(boxesSb.ToString()));

            static string ItemRow(int id, string name, int cat, int subCat, int bagSlots, int wear, int bind)
            {
                var cols = new string[43];
                Array.Fill(cols, "");
                cols[0] = id.ToString();
                cols[1] = name;
                cols[2] = cat.ToString();
                cols[3] = subCat.ToString();
                cols[7] = bagSlots.ToString();
                cols[18] = wear.ToString();
                cols[42] = bind.ToString();
                return string.Join('\t', cols);
            }

            File.WriteAllBytes(Path.Combine(mb.FullName, "items.txt"), Gb18030.GetBytes(
                "h\n" +
                ItemRow(5001, "木剑", 100, 11, 0, 100, 2) + "\n" +
                ItemRow(5002, "布包", 401, 11, 2, 0, 0) + "\n" +
                ItemRow(5003, "杂物", 900, 22, 0, 0, 0) + "\n"));

            var modelCols = new string[25];
            Array.Fill(modelCols, "0");
            modelCols[0] = "1"; modelCols[4] = "1";
            modelCols[24] = "5002";
            File.WriteAllBytes(Path.Combine(mb.FullName, "models.txt"),
                Gb18030.GetBytes("h\n" + string.Join('\t', modelCols) + "\n"));

            var careerCols = new string[17];
            Array.Fill(careerCols, "1");
            careerCols[0] = "2";
            careerCols[12] = "5001";
            careerCols[13] = "2001";
            careerCols[14] = "0*2*2001";
            File.WriteAllBytes(Path.Combine(mb.FullName, "careers.txt"),
                Gb18030.GetBytes("h\n" + string.Join('\t', careerCols) + "\n"));

            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");

            var cats = ItemCategoryIndex.FromTable(main.Manager.Table(41));
            Check.Equal("loaded", cats.Status);
            Check.Equal(2, cats.Candidates(11).Length);
            Check.Equal(5002, cats.Candidates(11)[0].ItemId);

            var plan = StarterInventory.BuildPlan(main, 1, 2);
            Check.Equal(1, plan.Level);
            Check.Equal(2, plan.Grants.Length);
            Check.Equal(1810, plan.Grants[0].FinalPosition);
            Check.Equal(1820, plan.Grants[1].FinalPosition);
            Check.Equal(12, plan.BoxCapacities1To10[4]);

            var unit = StarterInventory.PackStarterItemUnit(5001, 123456UL, 1810, 100, 100, 1, 8, 0);
            var pkt = WorldNoticeCodec.Encode(new InventoryAdd(new InventoryUnit(unit)));
            Check.Equal(127, pkt.Length);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void pet_workshop_and_interlocution_load_and_validate()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase2a-social-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            var ilocDir = Directory.CreateDirectory(Path.Combine(mb.FullName, "server", "script_excel", "interlocution"));

            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes(
                "hdr\n" +
                "pet\t308\tpets\t1\t1\t0\t" + string.Join('*', Enumerable.Repeat("0", 19)) + "\n"));
            var p1 = new string[19]; Array.Fill(p1, "0"); p1[1] = "5"; p1[18] = "3";
            var p2 = new string[19]; Array.Fill(p2, "0"); p2[1] = "10"; p2[18] = "2";
            File.WriteAllBytes(Path.Combine(mb.FullName, "pets.txt"),
                Gb18030.GetBytes("h\n" + string.Join('\t', p1) + "\n" + string.Join('\t', p2) + "\n"));

            var cfgRow = "2\tmb/server/script_excel/interlocution/teach.txt\tmb/server/script_excel/interlocution/quest.txt\t" +
                         string.Join('\t', Enumerable.Repeat("0", 14));
            File.WriteAllBytes(Path.Combine(ilocDir.FullName, "config.txt"),
                Gb18030.GetBytes("h\n" + cfgRow + "\n"));
            File.WriteAllBytes(Path.Combine(ilocDir.FullName, "teach.txt"),
                Gb18030.GetBytes("h\n1\ta\tb\tc\td\n"));
            File.WriteAllBytes(Path.Combine(ilocDir.FullName, "quest.txt"),
                Gb18030.GetBytes("h\n2\ta\tb\tc\td\te\tf\tg\th\ti\n"));

            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");
            var workshop = PetWorkshopIndex.FromTable(main.Manager.Table(308));
            Check.Equal("scanned", workshop.Query(5).Status);
            Check.Equal(3, workshop.Query(5).ActorCount);
            Check.Equal("outside_scan", workshop.Query(10).Status);

            var startup = InterlocutionStartup.Load(res);
            Check.Equal("loaded", startup.Status);
            Check.Equal(1, startup.Rows.Length);
            var report = InterlocutionInspector.InspectMember(res, startup.Rows[0].FilePath, "teaching_pool");
            Check.Equal("parsed", report.Status);
            Check.Equal(1, report.IntegerKeyRecords);
            Check.True(InterlocutionInspector.IsValidSolarDate("2026-02-28", 2026));
            Check.True(!InterlocutionInspector.IsValidSolarDate("2025-02-29", 2025));
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void method_groups_and_passive_groups_resolve_references()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase2a-skills-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes(
                "hdr\n" +
                "g181\t181\tg181\t1\t1\t0\t0*0*4\n" +
                "m182\t182\tm182\t1\t1\t0\t0*0*4\n" +
                "t183\t183\tt183\t0\t1\t0\t0*0*0*0*0\n" +
                "u199\t199\tu199\t1\t1\t0\t0*0*4\n" +
                "ut200\t200\tut200\t0\t1\t0\t0*0*0\n" +
                "pskill\t1039\tpskill\t1\t1\t0\t" + string.Join('*', Enumerable.Repeat("0", 18)) + "\n" +
                "pgroup\t1041\tpgroup\t1\t1\t0\t0*0*0*0*0*0*0*4\n"));

            File.WriteAllBytes(Path.Combine(mb.FullName, "g181.txt"), Gb18030.GetBytes("h\na\t1000\t2000\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "m182.txt"), Gb18030.GetBytes("h\na\t2000\t3000\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "t183.txt"), Gb18030.GetBytes("h\n3000\t1\t10002\t0\t4000\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "u199.txt"), Gb18030.GetBytes("h\na\t4000\t5000\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "ut200.txt"), Gb18030.GetBytes("h\n5000\t0\t10001\n"));

            var srow = new string[18]; Array.Fill(srow, "0"); srow[1] = "10"; srow[17] = "777";
            File.WriteAllBytes(Path.Combine(mb.FullName, "pskill.txt"), Gb18030.GetBytes("h\n" + string.Join('\t', srow) + "\n"));
            var grow = new string[8]; Array.Fill(grow, "0"); grow[1] = "99"; grow[7] = "5*15";
            File.WriteAllBytes(Path.Combine(mb.FullName, "pgroup.txt"), Gb18030.GetBytes("h\n" + string.Join('\t', grow) + "\n"));

            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");
            var units = MethodUnitIndex.FromTables(main.Manager.Tables, main.MissingMembers);
            var groups = MethodGroupIndex.FromTables(main.Manager.Tables, main.MissingMembers, units);

            Check.Equal(2000, groups.Resolve(1000, 0)!.TableId == 182 ? 2000 : 0);
            Check.Equal(1, groups.StartupEvents(2000)[1].Length);
            Check.Equal("found", groups.Children[(2000, 0)].Status);

            var passives = PassiveGroupIndex.FromTables(main.Manager.Tables, main.MissingMembers);
            Check.Equal("loaded", passives.Status);
            Check.Equal(99, passives.Query(777)!.GroupId);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
