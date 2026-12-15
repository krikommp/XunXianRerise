using System.Collections.Generic;
using System.Linq;
using static Server.Washi;

namespace Server;

public static class TimersTests
{
    [Test]
    public static void WashiStartAndEntryUseArchivedDelays()
    {
        var timers = new SceneTimers(KeyIndex.Registered(Check.ResourceRoot, 23));
        Check.True(timers.StartWashi(1_000) == (1UL, 601_000U));
        Check.True(timers.EnterWashi(600_000, 7, 1) == (2UL, 601_000U));
        var frame = new Frame("test", 0, 1, 1, 1, 1);
        Check.Equal(0, timers.Dispatch(600_999, frame, (_, _) => true).Count);
        Check.True(timers.Word(1) == 0);
        var events = timers.Dispatch(601_000, frame, (id, generation) => id == 7 && generation == 1);
        Check.True(events.SequenceEqual(new[] { "1", "2=guards_passed" }));
        Check.True(timers.Word(1) == 999);
    }

    [Test]
    public static void DeadlineWrapAndDelayLimit()
    {
        var timers = new SceneTimers();
        Check.True(timers.Schedule(0, 53_687_092) is null);
        Check.True(timers.Schedule(0, uint.MaxValue) is null);
        Check.True(timers.Schedule(uint.MaxValue - 39, 1) == (1UL, 0U));
        var frame = new WorldClock().Advance(0, false, false, uint.MaxValue - 39, null);
        Check.True(timers.Dispatch(0, frame, (_, _) => false).SequenceEqual(new[] { "1" }));
    }

    private static List<Effect> Run(int money, int bound, int server, int fee, bool allow)
    {
        var calls = new List<Effect>();
        SubMoney(new Player(money, bound, 2, 9), server, fee, effect =>
        {
            calls.Add(effect);
            return allow;
        });
        return calls;
    }

    [Test]
    public static void DebitAtThresholdOnlyReportsSuccessAfterHostAccepts()
    {
        var debit = new Debit(-50, 1062, 79, 1);
        Check.True(Run(10, 40, 3, 50, true).SequenceEqual(new Effect[] { debit, new Message(196, 50, 0) }));
        Check.True(Run(60, 0, 3, 50, false).SequenceEqual(new Effect[] { debit }));
        foreach (int fee in new[] { 0, -1 })
            Check.Equal(0, Run(0, 0, 3, fee, true).Count);
    }

    [Test]
    public static void InsufficientFundsPreserveBothTransfersAndDelayedNotice()
    {
        foreach (var (server, second) in new[] { (3, 2), (2, 9) })
        {
            Check.True(Run(10, 39, server, 50, false).SequenceEqual(new Effect[]
            {
                new ChangeServer(2), new ChangeServer(second), new Message(198, 50, 50)
            }));
        }
    }
}
