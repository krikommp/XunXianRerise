namespace Server;

static class PracticeStatsTests
{
    static byte[] Save(int profession, int career) => SavedPlayerState.UpdateAttributes(
        Convert.FromHexString("000B000B00FF"), new Dictionary<int, int>
        {
            [4] = 10, [5] = 20, [6] = -3, [8] = 99, [12] = 4, [13] = 5,
            [15] = 7, [33] = profession, [42] = career, [58] = 11
        });

    [Test]
    static void GrowthAccumulatesInTableOrderAndEquipmentOnlyAddsToHp()
    {
        byte[] raw = new byte[140];
        raw[1] = 7;
        raw[2] = raw[4] = 1;
        raw[12] = 8;
        raw[13] = 7; // Position 1800.
        raw[14] = raw[18] = 1;
        var blob = SavedInventory.Seed(Save(1, 3), [new InventoryUnit(raw)], new Dictionary<int, int> { [9] = 20 });
        var item = Enumerable.Repeat("", 25).ToArray();
        item[2] = "200";
        item[21] = "3";
        item[22] = "100";
        IReadOnlyList<string>? Row(int table, int key) => (table, key) switch
        {
            (32, 1) => ["", "", "", "", "", "", "", "1", "2", "3", "4", "5", "6"],
            (32, 2) => ["", "", "", "", "", "", "", "", "1", "5", "2", "", "1"],
            (41, 1) => item,
            _ => throw new InvalidOperationException()
        };
        var attrs = SaveDocument.Parse(PracticeStats.TrainingStats(Row, blob, 3)).Cells(10);
        Check.Equal(3, attrs[1]);
        Check.Equal(1, attrs[3]);
        Check.Equal(13, attrs[4]);
        Check.Equal(26, attrs[5]);
        Check.Equal(5, attrs[6]);
        Check.Equal(169, attrs[7]);
        Check.Equal(272, attrs[8]);
        Check.Equal(9, attrs[10]);
        Check.Equal(9, attrs[12]);
        Check.Equal(12, attrs[13]);
        Check.Equal(11, attrs[58]);
    }

    [Test]
    static void SpecialCasesClearBonusAndPreserveExistingMana()
    {
        foreach (var (profession, career, expectedHp) in new[] { (2, 1, 124), (1, 10, 114) })
        {
            var blob = PracticeStats.TrainingStats((_, _) =>
                ["", "", "", "", "", "", "", "", "1", "", "", "", "3", "", "2", "", "", "", "4"],
                Save(profession, career), 2);
            var attrs = SaveDocument.Parse(blob).Cells(10);
            Check.Equal(expectedHp, attrs[7]);
            Check.Equal(99, attrs[8]);
            Check.Equal(0, attrs[13]);
        }
    }

    [Test]
    static void LevelOneSkipsGrowthAndRoundsNegativeHalvesDown()
    {
        var blob = PracticeStats.TrainingStats((_, _) => throw new InvalidOperationException(), Save(1, 1), 1);
        var attrs = SaveDocument.Parse(blob).Cells(10);
        Check.Equal(1, attrs[1]);
        Check.Equal(104, attrs[7]);
        Check.Equal(205, attrs[8]);
        Check.Equal(5, attrs[10]);
    }
}
