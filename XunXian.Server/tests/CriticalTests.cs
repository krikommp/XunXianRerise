namespace Server;

static class CriticalTests
{
    [Test]
    static void NpcTableAndChannelSamples()
    {
        var fight = new int[23];
        fight[4] = 10;
        fight[6] = 20;
        fight[7] = 30;
        fight[16] = 2;
        fight[17] = 3;
        fight[22] = 4;
        Check.Equal((53, 82), CriticalRoll.NpcChances(fight));
        Check.Equal(124, CriticalRoll.NpcCriticalResist(fight));

        int draws = 0;
        var roll = new CriticalRoll(limit => { Check.Equal(10000, limit); return 299 + draws++; });
        Check.Equal(7, roll.Apply(5, 17, 300, -500));
        Check.Equal(5, roll.Apply(5, 18, 300, 0));
        Check.True(roll.Landed);
        roll.Landed = false;
        Check.Equal(5, roll.Apply(5, 17, 299, 0));
        Check.True(!roll.Landed);
        Check.Equal(8, roll.Apply(5, 18, 301, 1000));
        Check.Equal(2, draws);
    }

    [Test]
    static void AttackAndDefenseModifiers()
    {
        static int Attack(int kind, int attr) => (kind, attr) switch
        {
            (0, 0) => 4, (0, 2) => 10, (1, 17 or 18) => 20, (1, 19 or 20) => 500, _ => 0
        };
        static int Defense(int kind, int attr) => (kind, attr) switch
        {
            (0, 3) => 5, (1, 21) => 10, (1, 68) => 200, _ => 0
        };
        int Resolve(int stat, int sample) => new CriticalRoll(_ => sample).Resolve(
            100, stat, 100, Attack, new(30, 100, 300), 40, Defense);
        Check.Equal(154, Resolve(17, 99));
        Check.Equal(100, Resolve(17, 100));
        Check.Equal(156, Resolve(18, 119));
        Check.Equal(100, Resolve(18, 120));
    }

    [Test]
    static void HealingPulseUsesFinalPrimaryAndOwnSamples()
    {
        static int Modifier(int kind, int attr) => (kind, attr) switch
        {
            (0, 2) => 2, (1, 2) => 2000, (1, 20) => 300, _ => 0
        };
        int next = 57;
        var pulse = new HealingRoll(_ => next++) { Luck = 41 };
        int Heal() => pulse.Critical.Player(100, 18, new Dictionary<int, int> { [5] = 5 },
            [0, 0, 3], Modifier, new(10, 0, 700));
        Check.Equal(153, Heal());
        Check.Equal(153, Heal());
        pulse.Advance();
        Check.True(pulse.Luck is null && !pulse.Critical.Landed);
        Check.Equal(100, Heal());
    }

    [Test]
    static void MethodBranchesFollowExecutingStage()
    {
        var full = new int[59];
        full[48] = -1;
        full[57] = 7;
        full[58] = 9;
        var shortRow = new int[49];
        shortRow[48] = 5;
        var methods = CriticalMethod.Compile([
            (1001, 0, full), (2001, 0, full), (2001, 1, shortRow), (4077, 0, full),
            (3002, 0, full), (3002, 1, shortRow), (3002, 2, new int[49])
        ], new HashSet<int> { 2001 }, (raw, column) => raw < 0 ? column : raw);
        Check.Equal(4, methods.Count);
        Check.Equal(new CriticalMethod(14, 7, 9), methods[(2001, 0)]);
        Check.Equal(new CriticalMethod(5, 0, 0), methods[(2001, 1)]);
        Check.Equal(methods[(2001, 0)], methods[(4077, 1)]);
        Check.Equal(methods[(2001, 1)], methods[(3002, 0)]);
    }
}
