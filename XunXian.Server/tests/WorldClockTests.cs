namespace Server;

public static class WorldClockTests
{
    [Test]
    public static void StopPreservesPausedProgressAndResumeConsumesPendingStep()
    {
        var clock = new WorldClock();
        Check.Equal(new Frame("stopped", null, 0, 0, 0, 0), clock.Advance(1000, true, false, 900, null));
        Check.Equal(new Frame("clock_initialized", 1000, 0, 0, 0, 0), clock.Advance(1039, false, false, 1000, null));
        Check.Equal(new Frame("advanced", 1040, 1, 0, 1, 0), clock.Advance(1040, false, true, 1040, null));
        Check.Equal(new Frame("stopped", 1040, 0, 0, 1, 0), clock.Advance(1080, true, false, null, null));
        Check.Equal(new Frame("advanced", 1080, 1, 1, 2, 1), clock.Advance(1080, false, false, null, null));
    }

    [Test]
    public static void SignedWrapAndResyncWaitForNextFullStep()
    {
        var clock = new WorldClock();
        clock.Advance(0xfffffff0, false, false, null, null);
        Check.Equal(new Frame("waiting", 0xfffffff0, 0, 0, 0, 0), clock.Advance(23, false, false, null, null));
        Check.Equal(new Frame("advanced", 24, 1, 1, 1, 1), clock.Advance(24, false, false, null, null));
        Check.Equal(new Frame("catchup_capped", 1030, 11, 11, 12, 12), clock.Advance(1024, false, false, null, 1030));
        Check.Equal(new Frame("clock_resynchronized", 2071, 1, 1, 13, 13), clock.Advance(2031, false, false, null, 2040));
        Check.Equal(new Frame("waiting", 2071, 0, 0, 13, 13), clock.Advance(2000, false, false, null, null));
        Check.Equal(new Frame("waiting", 2071, 0, 0, 13, 13), clock.Advance(2110, false, false, null, null));
        Check.Equal(new Frame("advanced", 2111, 1, 1, 14, 14), clock.Advance(2111, false, false, null, null));
    }

    [Test]
    public static void FirstPollKeepsRemainderUntilEleventhStepCapsCatchup()
    {
        var clock = new WorldClock();
        Check.Equal(new Frame("advanced", 400, 10, 10, 10, 10), clock.Advance(439, false, false, 0, 450));
        Check.Equal(new Frame("advanced", 440, 1, 1, 11, 11), clock.Advance(440, false, false, null, null));
        Check.Equal(new Frame("catchup_capped", 885, 11, 0, 22, 11), clock.Advance(880, false, true, null, 885));
        Check.Equal(new Frame("advanced", 925, 1, 1, 23, 12), clock.Advance(925, false, false, null, null));
    }
}
