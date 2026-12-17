using XunXian.Core;
using System.Text;
using XunXian.Gameplay.Careers;
using XunXian.Gameplay.Combat;
using XunXian.Gameplay.Practice;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Mount;
using XunXian.Resources.World;

namespace Server;

static class Phase2dCareerPracticeTests
{
    static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void boss_practice_and_training_roster_boost_and_validate_saves()
    {
        Check.Equal(14, BossPractice.Bosses.Count);
        Check.Equal(5000, BossPractice.PowerAt(BossPractice.AutoTier, 1));
        Check.Equal(480000, BossPractice.PowerAt(BossPractice.AutoTier, 14));
        Check.Equal(6_000_000, BossPractice.HealthAt(BossPractice.AutoTier, 13));

        var blob = SaveWriter.EncodePlayerSave(onlyId: 90001, accountId: 7001);
        blob = SaveDelta.Append(blob, SaveWriter.Array(10, new Dictionary<int, int>
        {
            [0] = 57, [1] = 100, [3] = 10, [4] = 10, [5] = 10, [7] = 100, [8] = 100, [33] = 1, [42] = 5
        }));

        var boosted = BossPractice.BoostRole(blob, tier: 1, stage: 1);
        var attrs = SaveDocument.Parse(boosted).Cells(10);
        Check.Equal(5010, attrs[3]);
        Check.Equal(100100, attrs[7]);
        Check.Equal(50100, attrs[8]);

        Check.Equal(59729, TrainingRoster.TrainingWeapon(1)!.Value);
        Check.True(TrainingRoster.TrainingWeapon(5) == null);
    }

    [Test]
    static void ride_skills_and_career_models_check_seats_and_states()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase2d-ride-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes(
                "h\n" +
                "link\t84\tlink\t0\t1\t0\t0\n" +
                "ride\t85\tride\t0\t1\t0\t0\n"));

            var linkCols = new string[19];
            Array.Fill(linkCols, "0");
            linkCols[0] = "500"; linkCols[18] = "1*2";
            File.WriteAllBytes(Path.Combine(mb.FullName, "link.txt"), Gb18030.GetBytes("h\n" + string.Join("\t", linkCols) + "\n"));

            var rideCols = new string[37];
            Array.Fill(rideCols, "");
            rideCols[0] = "900"; rideCols[4] = "500"; rideCols[6] = "2"; rideCols[8] = "1"; rideCols[16] = "7001";
            File.WriteAllBytes(Path.Combine(mb.FullName, "ride.txt"), Gb18030.GetBytes("h\n" + string.Join("\t", rideCols) + "\n"));

            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");

            var seat = RideSeat.Attach(main.Manager, rideId: 900, carActor: 12, seat: 1);
            Check.Equal(0, seat.Check(7001, role: 1, rideOwned: true));
            Check.Equal(0x1B5, seat.Check(7001, role: 3, rideOwned: true));
            Check.Equal(0, seat.Check(7001, role: 10, rideOwned: true));
            Check.Equal(0x37B, seat.Check(9999, role: 10, rideOwned: true));

            var effects = new Dictionary<int, (int Serial, double Deadline)> { [8001] = (1, 50.0) };
            Check.True(QimenSkills.FishMarked(effects, 8001, 40.0));
            Check.Equal(8001, SoulSkills.ActiveStance(effects, [8001], 40.0));
            Check.True(RangedSkills.TryApplyBoltEffect(effects, 8002, 2, 10.0, 5));

            var ctx = new CombatEffectContext(main.Manager);
            ctx.EffectsByGroup[8001] = new CombatEffectSpec(8001, 1, 0, 10, new Dictionary<(int, int), int> { [(0, 1)] = 500 }, new HashSet<int>());
            Check.Equal(500, TianjunSkills.HealthBonus(ctx, [8001]));

            var ring = new RingFlight(3095, new FlightSpec(2f, 1, 10, false).Start(new Vec3F(0, 0, 0), new Vec3F(10, 0, 0), 0, 0), maxBounces: 3);
            Check.True(ring.CanBounce);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
