using static Server.SavedSkills;

namespace Server;

static class SavedSkillsTests
{
    static byte[] Save(string groups = "") => Convert.FromHexString("000B000B00" + groups + "FF");

    [Test]
    static void SkillsReplayClearUpsertAndDelete()
    {
        var blob = Save("104B001301000700030011024B00" +
            "104B00130100080002001301000900040011" + "104B001201000800050014090011");
        var skills = ReadPlayerSkills(blob);
        Check.Equal(1, skills.Count);
        Check.Equal(5, skills[8]);
    }

    [Test]
    static void GrantsAppendOnlyNewSkillsInRequestOrder()
    {
        var first = GrantPlayerSkills(Save(), [7]);
        var (blob, added) = GrantPlayerSkills(first.Blob, [65535, 7, 3, 65535],
            new Dictionary<int, int> { [65535] = 255, [3] = 2 });
        Check.True(added.SequenceEqual([65535, 3]));
        Check.True(blob.SequenceEqual(Save("104B001301000700010011104B00130100FFFFFF001301000300020011")));
        Check.Equal(1, ReadPlayerSkills(blob)[7]);
        var retry = GrantPlayerSkills(blob, [7, 3]);
        Check.True(retry.Blob == blob && retry.Added.Length == 0);
    }

    [Test]
    static void ShortcutsSeedOnlyMissingArrays()
    {
        var (blob, seeded) = SeedPlayerShortcuts(Save(), [(4, 2, 65535), (0, 1, 300)]);
        Check.True(seeded);
        var shortcuts = ReadPlayerShortcutProperties(blob);
        Check.Equal(2, shortcuts[22][4]);
        Check.Equal(300, shortcuts[23][0]);
        Check.Equal(65535, shortcuts[23][4]);
        foreach (var existing in new[] { blob, Save("20160021"), Save("021700") })
        {
            var retry = SeedPlayerShortcuts(existing, [(1, 1, 2)]);
            Check.True(!retry.Seeded && retry.Blob == existing);
        }
    }

    [Test]
    static void SoldierAutoReplacesOnlyOnePairAndPreservesSparseSlots()
    {
        var blob = Save("2056002204010021104B0013010007000300112056002268FFFF21");
        Check.True(UpdateSoldierAuto(blob, 22, [0, 0]) == blob);
        var updated = UpdateSoldierAuto(blob, 21, [65535, 300]);
        Check.True(ReadSoldierAuto(updated, 20).SequenceEqual([1, 0]));
        Check.True(ReadSoldierAuto(updated, 21).SequenceEqual([65535, 300]));
        Check.Equal(3, ReadPlayerSkills(updated)[7]);
        var document = SaveDocument.Parse(updated);
        Check.Equal(1, document.Properties(86).Count());
        Check.Equal(65535, (int)document.Cells(86)[25]);
    }

    static void Reject(string code, Action action)
    {
        try { action(); }
        catch (InvalidDataException e) when (e.Message == code) { return; }
        throw new Exception($"Expected {code}");
    }

    [Test]
    static void InvalidSkillShortcutAndSummonInputsAreRejected()
    {
        Reject("SKILL_ID", () => GrantPlayerSkills(Save(), [0]));
        Reject("SKILL_RANK", () => GrantPlayerSkills(Save(), [1], new Dictionary<int, int> { [1] = 256 }));
        Reject("INVALID_SHORTCUT", () => SeedPlayerShortcuts(Save(), [(1, 2, 3), (1, 1, 4)]));
        Reject("SUMMON_TYPE", () => ReadSoldierAuto(Save(), 19));
        Reject("SUMMON_SKILL", () => UpdateSoldierAuto(Save(), 20, [65536, 0]));
        Reject("SUMMON_AUTO_CAPACITY", () => ReadSoldierAuto(Save("205600226C010021"), 20));
    }
}
