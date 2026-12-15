namespace Server;

static class RevivalTests
{
    static Dictionary<(int, int), int> Requirements() => new()
    {
        [(4, 3005)] = 11, [(7, 5033)] = 22, [(8, 5005)] = 33
    };

    static string[] Row(int table, int key)
    {
        var cells = Enumerable.Repeat("", 40).ToArray();
        switch (table, key)
        {
            case (193, 3035 or 3025):
            case (187, 5023 or 5024 or 5012):
                cells[2] = "10*11*12";
                cells[5] = key == 3035 ? "6" : "4";
                cells[10] = "2048";
                cells[20] = "7";
                cells[21] = key == 3035 ? "-210042" : "60";
                cells[23] = "5";
                cells[24] = key == 5024 ? "1" : "0";
                break;
            case (194 or 188, 10): cells[6] = "2"; cells[10] = "16"; break;
            case (194 or 188, 11): cells[6] = "3"; break;
            case (194 or 188, 12):
                cells[2] = "20*21";
                cells[6] = "5";
                cells[10] = "18";
                cells[39] = "-20001";
                break;
            case (195 or 189, 20): cells[2] = "20001"; break;
            case (195 or 189, 21):
                cells[2] = "20002";
                cells[3] = "1";
                cells[4] = "100";
                cells[5] = "20";
                break;
            case (206, 42): cells[13] = "90*80"; break;
            case (209, _): cells[11] = (key % 100).ToString(); break;
            default: throw new Exception($"Unexpected row {table}/{key}");
        }
        return cells;
    }

    [Test]
    static void RevivalCompilation()
    {
        var requirements = Requirements();
        var revival = Revival.Compile(Row, 0.5, requirements);
        Check.True(Revival.ReviveSkills.SequenceEqual(new[] { 3035, 3025, 5023, 5024, 5012 }));
        Check.Equal(5, revival.Skills.Count);
        Check.Equal(new RevivalSkill(8, 7, 90, 35, 0.2, 0.24, 0.4, true, 9), revival.Skills[3035]);
        Check.Equal(new RevivalSkill(8, 7, 60, 12, 0.2, 0.24, 0.4, false, 9), revival.Skills[5012]);
        Check.Equal(5024, revival.PeaceOnly.Single());
        Check.Equal(11, requirements[(4, 3035)]);
        Check.Equal(11, requirements[(4, 3025)]);
        Check.Equal(22, requirements[(7, 5023)]);
        Check.Equal(22, requirements[(7, 5024)]);
        Check.Equal(33, requirements[(8, 5012)]);
    }

    [Test]
    static void RevivalRejectsUnexpectedRows()
    {
        foreach (var (table, key, column, value) in new[]
        {
            (193, 3035, 2, "10*12"), (193, 3035, 10, "0"), (193, 3035, 23, "4"),
            (194, 12, 2, "20"), (194, 12, 2, "21*21"), (194, 12, 39, "0"),
            (195, 21, 4, "99"), (195, 21, 5, "21"), (193, 3035, 21, "-10000")
        })
        {
            string[] InvalidRow(int t, int k)
            {
                var cells = Row(t, k);
                if ((t, k) == (table, key)) cells[column] = value;
                return cells;
            }
            try { Revival.Compile(InvalidRow, 1, Requirements()); }
            catch (InvalidDataException) { continue; }
            throw new Exception($"Accepted invalid {table}/{key}[{column}] = {value}");
        }
    }

    [Test]
    static void RevivalOfferDefaults()
    {
        var offer = new RevivalOffer(17, (1, 2, 3), 71);
        Check.Equal(0, offer.HealthPercent);
        Check.Equal(new RevivalOffer(17, (1, 2, 3), 71, 20), offer with { HealthPercent = 20 });
    }
}
