using XunXian.Core;
using XunXian.Gameplay.Careers;
using XunXian.Gameplay.Practice;
using XunXian.Gameplay.Skills;
using XunXian.Resources.Tables;

namespace Server;

static class M4CareerCombatTests
{
    [Test]
    static void all_14_career_and_practice_modules_execute_mechanics()
    {
        Check.Equal(130, FireSkills.ComputeBurnDamage(100, stacks: 2));

        var seed = new ThunderSeed(1, 2, new Vec3F(5, 0, 5), expiresAt: 20.0, damage: 300);
        Check.Equal(300, seed.TryDetonate(new Vec3F(6, 0, 5), radiusMetres: 3f, now: 10.0)!.Value);
        Check.True(seed.TryDetonate(new Vec3F(50, 0, 5), radiusMetres: 3f, now: 10.0) == null);

        var orb = new WaterOrb(new OrbSpec(3021, 5f, 10, 2), new Vec3F(0, 0, 0), 20.0, 12.0);
        Check.True(!orb.TryPulse(11.0));
        Check.True(orb.TryPulse(12.0));
        var cooldowns = new Dictionary<int, double>();
        var order = QimenSkills.TryIssueOrder(true, new SoldierSkill(3061, 5, 8f, 120), 99, 1, cooldowns, 10.0);
        Check.True(order != null);
        Check.True(QimenSkills.TryIssueOrder(true, new SoldierSkill(3061, 5, 8f, 120), 99, 1, cooldowns, 12.0) == null);

        var boltEffects = new Dictionary<int, (int Serial, double Deadline)>();
        Check.True(RangedSkills.InRangeAndApplyBolt(new RangedBoltSpec(3001, 501, 5, 20f), 15f, boltEffects, 1, 10.0));
        Check.True(!RangedSkills.InRangeAndApplyBolt(new RangedBoltSpec(3001, 501, 5, 20f), 25f, boltEffects, 2, 10.0));

        var ring = new RingFlight(3095, new FlightSpec(2f, 1, 10, false).Start(new Vec3F(0, 0, 0), new Vec3F(10, 0, 0), 0, 0), maxBounces: 2);
        Check.True(ring.TryBounce(new Vec3F(15, 0, 0)));
        Check.True(ring.TryBounce(new Vec3F(20, 0, 0)));
        Check.True(!ring.TryBounce(new Vec3F(25, 0, 0)));

        var ghost = new GhostField(5004, new Vec3F(0, 0, 0), 5f, 20.0, 12.0);
        Check.True(ghost.TryPulse(12.0, new Vec3F(3, 0, 0), 2f));

        Check.Equal(120, SoulSkills.ComputeHealAmount(new SoulHealing(5047, 100, 2, 5), stanceActive: true));

        var banner = new Banner(new BannerSpec(4074, 8f, 20, 2, 901), new Vec3F(0, 0, 0), 20.0, 12.0);
        Check.True(banner.TryPulse(12.0, new Vec3F(4, 0, 0)));
        var gp = new GroundPulse(4078, new Vec3F(0, 0, 0), 4f, 10.0);
        Check.True(gp.IsDue(10.0, new Vec3F(2, 0, 0)));

        var chain = WarriorSkills.SelectThunderChain(new ThunderSpec(2004, 2, 10f, 100), new Vec3F(0, 0, 0),
            [(1, new Vec3F(8, 0, 0)), (2, new Vec3F(2, 0, 0)), (3, new Vec3F(5, 0, 0))]);
        Check.Equal(2, chain.Count);
        Check.Equal(2, chain[0]);
        Check.Equal(3, chain[1]);

        var trap = new WindTrap(2032, new Vec3F(0, 0, 0), 3f, 20.0);
        Check.True(trap.TryTrigger(new Vec3F(1, 0, 0), 10.0));
        Check.True(!trap.TryTrigger(new Vec3F(1, 0, 0), 11.0));

        var run = new BossRunState(startStage: 13, boostTier: BossPractice.AutoTier);
        Check.True(run.AdvanceOnDefeat());
        Check.Equal(14, run.Stage);
        Check.True(!run.AdvanceOnDefeat());
        Check.True(run.Cleared);
    }

    [Test(RequiresEnvironment = "XX_MAIN_ROOT")]
    static void real_dpk_verifies_career_and_ride_tables()
    {
        var root = Environment.GetEnvironmentVariable("XX_MAIN_ROOT")!;
        var manager = ResourceCatalog.Read(root).OpenTableManager([
            KnownTableIds.Level,
            KnownTableIds.RideLink,
            KnownTableIds.Ride,
            KnownTableIds.Career,
        ]);

        var career = CareerTableRow.Read(manager, 1);
        Check.True(career.InitialSkills.Length > 0);
        var skills = FieldPractice.TrainingSkills(manager, 1, 1);
        Check.True(skills.Count > 0);

        var rideTable = manager.Table(KnownTableIds.Ride);
        int rideId = rideTable.ByKey.Keys.OrderBy(k => k).First(k =>
        {
            var r = RideTableRow.Read(manager, k);
            return r.MaxSeats >= 1 && r.ConnectionId > 0 && manager.Table(KnownTableIds.RideLink).ByKey.ContainsKey(r.ConnectionId);
        });
        var seat = RideSeat.Attach(manager, rideId, carActor: 10, seat: 1);
        Check.True(seat.RideId == rideId);
    }
}
