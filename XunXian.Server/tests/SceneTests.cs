using System;
using System.Diagnostics;
using System.IO;
using System.Linq;

namespace Server;

public static class SceneTests
{
    private const string Starter = "7 8 100 60 75 12 101 5 102 103 2 25";
    private const string Create = "create 1 10 0 0 " + Starter;
    private const string Move = "move 1 1 0 42 -5 20";
    private const string Equipment = "weapon:101:1:weapon outfit:102:1:outfit";

    private sealed class Scratch : IDisposable
    {
        public string Journal { get; } = Path.Combine(Path.GetTempPath(), $"scene80-{Guid.NewGuid():N}.log");
        public long Length => new FileInfo(Journal).Length;
        public void Dispose() => File.Delete(Journal);
    }

    private static void Expect(World scene, string command, string expected = "OK") =>
        Check.Equal(expected, scene.Execute(command));

    private static void ExpectOpenFailure(string path)
    {
        try
        {
            using var unexpected = new World(path);
        }
        catch (IOException) { return; }
        throw new InvalidOperationException("Expected IOException opening " + path);
    }

    [Test]
    public static void FreshRoleRecoversInventoryAppearanceAndConsumption()
    {
        using var scratch = new Scratch();
        using (var scene = new World(scratch.Journal, 8))
        {
            Expect(scene, Create);
            Expect(scene, "preview 1 10", "OK 7 8 0 0");
            Expect(scene, "preview 1 11", "ERR world:WrongAccount");
            Expect(scene, "enter 1 11 0", "ERR world:WrongAccount");
            Expect(scene, "snapshot 1 1", "ERR world:StaleSession");
        }
        using (var scene = new World(scratch.Journal, 8))
        {
            Expect(scene, "preview 1 10", "OK 7 8 0 0");
            Expect(scene, "enter 1 10 0", "OK 1");
            Expect(scene, "role 1 1", "OK 0 0 0 1 60 75 17 0 0 100 75");
            Expect(scene, "nearby 1 1", "OK 1:0:0:7:8:1:101:102");
            Expect(scene, "bag 1 1", "OK 0:103:2:consumable " + Equipment);
            Expect(scene, "preview 1 10", "OK 7 8 1 1");
            Expect(scene, "role-action 1 1 0 1 outfit 0", "OK 1 0 0");
            Expect(scene, "role-action 1 1 1 2 bag-move weapon 1", "OK 2 0 0");
            Expect(scene, "role 1 1", "OK 2 0 0 1 60 75 12 0 0 100 75");
            Expect(scene, "nearby 1 1", "OK 1:0:0:7:8:1:0:0");
            Expect(scene, "role-action 1 1 2 3 bag-move 0 weapon", "ERR role:IncompatibleSlot");
            Expect(scene, "snapshot 1 1", "OK 2 0 0");
            Expect(scene, "role-action 1 1 2 3 use 0", "OK 3 0 0");
            Expect(scene, "role 1 1", "OK 3 0 0 1 85 75 12 0 0 100 75");
            Expect(scene, "bag 1 1", "OK 0:103:1:consumable 1:101:1:weapon outfit:102:1:outfit");
            Expect(scene, "enter 1 10 1", "OK 2");
            Expect(scene, "role-action 1 1 3 4 use 0", "ERR world:StaleSession");
            Expect(scene, "move 1 2 3 3 0 0", "ERR world:OperationConflict");
            Expect(scene, "leave 1 2");
        }
        using var reopened = new World(scratch.Journal, 8);
        Expect(reopened, Create, "ERR world:CharacterExists");
        Expect(reopened, "enter 1 10 2", "OK 3");
        Expect(reopened, "role-action 1 3 2 3 use 0", "OK 3 0 0");
        Expect(reopened, "role 1 3", "OK 3 0 0 1 85 75 12 0 0 100 75");
        Expect(reopened, "bag 1 3", "OK 0:103:1:consumable 1:101:1:weapon outfit:102:1:outfit");
        Expect(reopened, "nearby 1 3", "OK 1:0:0:7:8:1:0:0");
        Expect(reopened, "role-action 1 3 3 4 bag-move 1 weapon", "OK 4 0 0");
        Expect(reopened, "role-action 1 3 4 5 outfit 1", "OK 5 0 0");
        Expect(reopened, "role-action 1 3 5 6 use 0", "OK 6 0 0");
        Expect(reopened, "role 1 3", "OK 6 0 0 1 100 75 17 0 0 100 75");
        Expect(reopened, "nearby 1 3", "OK 1:0:0:7:8:1:101:102");
        Expect(reopened, "bag 1 3", "OK " + Equipment);
        Expect(reopened, "role-action 1 3 6 7 use 0", "ERR role:EmptySlot");
    }

    [Test]
    public static void RejectedRoleChangesDoNotAppendToTheJournal()
    {
        using var scratch = new Scratch();
        using var scene = new World(scratch.Journal);
        long before = scratch.Length;
        Expect(scene, Create.Replace("100 60", "100 101"), "ERR role:InvalidStarterProfile");
        Check.Equal(before, scratch.Length);
        Expect(scene, Create.Replace("100 60", "100 100"));
        Expect(scene, "enter 1 10 0", "OK 1");
        before = scratch.Length;
        Expect(scene, "role-action 1 1 0 1 use 32", "ERR role:InvalidSlot");
        Expect(scene, "role-action 1 1 0 1 use 0", "ERR role:HealthFull");
        Expect(scene, "role-action 1 1 0 1 use weapon", "ERR role:NotUsable");
        Expect(scene, "role 1 1", "OK 0 0 0 1 100 75 17 0 0 100 75");
        Expect(scene, "bag 1 1", "OK 0:103:2:consumable " + Equipment);
        Expect(scene, "snapshot 1 1", "OK 0 0 0");
        Check.Equal(before, scratch.Length);
    }

    [Test]
    public static void TwoProcessesRecoverBothPlayersAndTheLastReceipt()
    {
        using var scratch = new Scratch();
        void Run(string phase, string expected)
        {
            var start = new ProcessStartInfo(Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet")
            {
                UseShellExecute = false,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                ArgumentList = { typeof(Program).Assembly.Location, "replay", phase, scratch.Journal }
            };
            using var child = Process.Start(start) ?? throw new InvalidOperationException("Could not start replay");
            var stderr = child.StandardError.ReadToEndAsync();
            string stdout = child.StandardOutput.ReadToEnd();
            child.WaitForExit();
            if (child.ExitCode != 0) throw new InvalidOperationException(stderr.GetAwaiter().GetResult());
            Check.Equal(expected, stdout.Trim());
        }
        Run("initial", "scene=80 takeover=ok late_leave=rejected a_revision=2 b_revision=1");
        Run("resume", "scene=80 recovery=ok replay=deduplicated a_generation=3 b_generation=2");
    }

    [Test]
    public static void InvalidOwnerRevisionAndOperationPayloadLeaveNoChanges()
    {
        using var scratch = new Scratch();
        using var scene = new World(scratch.Journal);
        Expect(scene, "create-basic 1 10 0 0");
        long before = scratch.Length;
        Expect(scene, "create-basic 1 10 0 0", "ERR world:CharacterExists");
        Expect(scene, "enter 1 11 0", "ERR world:WrongAccount");
        Expect(scene, "snapshot 1 1", "ERR world:StaleSession");
        Check.Equal(before, scratch.Length);
        Expect(scene, "enter 1 10 0", "OK 1");
        Expect(scene, Move, "OK 1 -5 20");
        before = scratch.Length;
        Expect(scene, "move 1 1 0 43 -5 20", "ERR world:RevisionConflict");
        Expect(scene, "move 1 1 0 42 0 0", "ERR world:OperationConflict");
        Expect(scene, Move, "OK 1 -5 20");
        Check.Equal(before, scratch.Length);
        Expect(scene, "snapshot 1 1", "OK 1 -5 20");
        Expect(scene, "move 1 1 1 44 0 0", "OK 2 0 0");
        Expect(scene, Move, "OK 1 -5 20");
        Expect(scene, "snapshot 1 1", "OK 2 0 0");
    }

    [Test]
    public static void SameJournalHasOneWriterAndSessionsAreScopedToAScene()
    {
        using var a = new Scratch();
        using var b = new Scratch();
        using var other = new World(b.Journal);
        using (var first = new World(a.Journal))
        {
            Expect(first, "create-basic 1 10 0 0");
            Expect(other, "create-basic 1 10 0 0");
            Expect(first, "enter 1 10 0", "OK 1");
            // The wire protocol identifies sessions by local player and generation only.
            Expect(other, Move, "ERR world:StaleSession");
            Expect(other, "enter 1 10 0", "OK 1");
            Expect(first, Move, "OK 1 -5 20");
            Expect(other, "snapshot 1 1", "OK 0 0 0");
            ExpectOpenFailure(a.Journal);
        }
        using var reopened = new World(a.Journal);
        Expect(reopened, "snapshot 1 1", "ERR world:StaleSession");
    }

    [Test]
    public static void StartupDiscardsOnlyAnIncompleteTail()
    {
        using var scratch = new Scratch();
        using (var scene = new World(scratch.Journal))
        {
            Expect(scene, "create-basic 1 10 0 0");
            Expect(scene, "enter 1 10 0", "OK 1");
            Expect(scene, Move, "OK 1 -5 20");
        }
        long before = scratch.Length;
        File.AppendAllText(scratch.Journal, "move 1 1 1 43");
        using var reopened = new World(scratch.Journal);
        Check.Equal(before, scratch.Length);
        Expect(reopened, "enter 1 10 1", "OK 2");
        Expect(reopened, "snapshot 1 2", "OK 1 -5 20");
    }

    [Test]
    public static void StartupReportsADamagedCompleteRecordWithoutModifyingIt()
    {
        using var scratch = new Scratch();
        using (var scene = new World(scratch.Journal))
            Expect(scene, "create-basic 1 10 0 0");
        byte[] damaged = File.ReadAllBytes(scratch.Journal);
        Check.Equal((byte)'\n', damaged[^1]);
        // Change a valid coordinate while retaining the original checksum and line terminator.
        int start = damaged.AsSpan().IndexOf("create-basic 1 10 0 0"u8);
        Check.True(start >= 0);
        damaged[start + "create-basic 1 10 ".Length] = (byte)'1';
        File.WriteAllBytes(scratch.Journal, damaged);
        ExpectOpenFailure(scratch.Journal);
        Check.True(damaged.SequenceEqual(File.ReadAllBytes(scratch.Journal)));
    }

    [Test]
    public static void TrialRequiresPrerequisiteAndRecoversDropAndRewardsAcrossRestarts()
    {
        using var scratch = new Scratch();
        using (var scene = new World(scratch.Journal))
        {
            Expect(scene, "define-quest 10 0 0 0 0 0 0 17");
            Expect(scene, "define-quest 11 10 0 0 120 121 37 0");
            Expect(scene, "define-skill 1 8 8 19 3");
            Expect(scene, "spawn 25 120 6 0 20");
            Expect(scene, "spawn 26 120 6 0 33");
            Expect(scene, "spawn 27 120 6 0 33");
            Expect(scene, Create);
            Expect(scene, "create 2 12 6 0 " + Starter);
            Expect(scene, "enter 1 10 0", "OK 1");
            Expect(scene, "enter 2 12 0", "OK 1");
            Expect(scene, "move 1 1 0 1 100 100", "OK 1 100 100");
            Expect(scene, "trial-action 1 1 1 2 accept 10", "ERR trial:OutOfRange");
            Expect(scene, "trial-action 1 1 1 2 cast 1 25", "ERR trial:OutOfRange");
            Expect(scene, "role 1 1", "OK 1 100 100 1 60 75 17 0 0 100 75");
            Expect(scene, "move 1 1 1 2 0 0", "OK 2 0 0");
            Expect(scene, "trial-action 1 1 2 3 accept 11", "ERR trial:UnmetPrerequisite");
            Expect(scene, "trial-action 1 1 2 3 accept 10", "OK 3 0 0");
            Expect(scene, "trial-action 1 1 3 4 turn-in 10", "OK 4 0 0");
            Check.Equal(17UL, scene.Balance(1, 1));
            Expect(scene, "trial-action 1 1 4 5 cast 1 25", "OK 5 0 0");
            Expect(scene, "monster 25", "OK 0 none");
            Expect(scene, "trial-action 1 1 5 6 accept 11", "OK 6 0 0");
            Expect(scene, "quest 1 1 11", "OK Accepted");
            Expect(scene, "trial-action 1 1 6 7 turn-in 11", "ERR trial:QuestNotReady");
            Expect(scene, "trial-action 1 1 6 7 cast 1 26", "OK 7 0 0");
            Expect(scene, "monster 26", "OK 13 none");
            Expect(scene, "trial-action 1 1 7 8 cast 1 26", "OK 8 0 0");
            Expect(scene, "trial-action 1 1 7 8 cast 1 26", "OK 8 0 0");
            Expect(scene, "role 1 1", "OK 8 0 0 1 60 18 17 0 17 100 75");
            Expect(scene, "quest 1 1 11", "OK DropAvailable");
            Expect(scene, "monster 26", "OK 0 1");
            Expect(scene, "trial-action 1 1 8 9 cast 1 27", "ERR trial:InsufficientEnergy");
            Expect(scene, "trial-action 2 1 0 1 pickup 26", "ERR trial:DropUnavailable");
            Expect(scene, "trial-action 1 1 8 9 pickup 26", "ERR trial:OutOfRange");
        }
        using (var scene = new World(scratch.Journal))
        {
            Expect(scene, "monster 26", "OK 0 1");
            Expect(scene, "enter 1 10 1", "OK 2");
            Expect(scene, "trial-action 1 1 8 9 pickup 26", "ERR world:StaleSession");
            Expect(scene, "move 1 2 8 9 6 0", "OK 9 6 0");
            Expect(scene, "trial-action 1 2 9 10 pickup 26", "OK 10 6 0");
            Expect(scene, "trial-action 1 2 9 10 pickup 26", "OK 10 6 0");
            Expect(scene, "monster 26", "OK 0 none");
            Expect(scene, "quest 1 2 11", "OK Ready");
            Expect(scene, "bag 1 2", "OK 0:103:2:consumable 1:121:1:quest-11 " + Equipment);
            Expect(scene, "trial-action 1 2 10 11 turn-in 11", "ERR trial:OutOfRange");
            Expect(scene, "move 1 2 10 11 0 0", "OK 11 0 0");
            Expect(scene, "trial-action 1 2 11 12 turn-in 11", "OK 12 0 0");
        }
        using (var scene = new World(scratch.Journal))
        {
            Expect(scene, "enter 1 10 2", "OK 3");
            Expect(scene, "trial-action 1 3 11 12 turn-in 11", "OK 12 0 0");
            Expect(scene, "trial-action 1 3 12 13 turn-in 11", "ERR trial:QuestNotReady");
            Expect(scene, "quest 1 3 11", "OK Complete");
            Expect(scene, "role 1 3", "OK 12 0 0 1 60 18 17 37 17 100 75");
            Expect(scene, "bag 1 3", "OK 0:103:2:consumable " + Equipment);
            Expect(scene, "snapshot 1 3", "OK 12 0 0");
            Expect(scene, "role-action 1 3 12 13 debit 18", "ERR role:InsufficientBoundCurrency");
            Expect(scene, "role-action 1 3 12 13 debit 10", "OK 13 0 0");
            Expect(scene, "role-action 1 3 12 13 debit 10", "OK 13 0 0");
            Check.Equal(7UL, scene.Balance(1, 3));
        }
        using var recovered = new World(scratch.Journal);
        Expect(recovered, "enter 1 10 3", "OK 4");
        Expect(recovered, "role-action 1 4 12 13 debit 10", "OK 13 0 0");
        Expect(recovered, "role-action 1 4 12 13 debit 7", "ERR world:OperationConflict");
        Check.Equal(7UL, recovered.Balance(1, 4));
        Expect(recovered, "role-action 1 4 13 14 debit 7", "OK 14 0 0");
        Check.Equal(0UL, recovered.Balance(1, 4));
    }

    [Test]
    public static void WashiOnlyChargesAutomaticEntryOnceAndRecovers()
    {
        using var scratch = new Scratch();
        using (var scene = new World(scratch.Journal))
        {
            Expect(scene, "define-quest 10 0 0 0 0 0 0 120");
            Expect(scene, Create);
            Expect(scene, "enter 1 10 0", "OK 1");
            Expect(scene, "trial-action 1 1 0 1 accept 10", "OK 1 0 0");
            Expect(scene, "trial-action 1 1 1 2 turn-in 10", "OK 2 0 0");
            var timers = new SceneTimers(KeyIndex.Registered(Check.ResourceRoot, 23));
            Check.True(timers.StartWashi(0).HasValue);
            Check.True(timers.ScheduleEntry(599000, 25, 1, 1, 481, 1, 999).HasValue);
            Check.True(timers.EnterWashi(599000, 1, 1).HasValue);
            Check.True(timers.EnterWashi(599000, 1, 1).HasValue);
            var frame = new WorldClock().Advance(600000, false, false, 599960, null);
            Check.Equal("1 2=guards_passed 3=paid 4=debit_failed", string.Join(" ", timers.Poll(600000, frame, scene, 50)));
            Check.Equal(70UL, scene.Balance(1, 1));
            Check.Equal(new SceneMessage(1, 1, 196, 50), timers.DrainMessages().Single());
        }
        using var reopened = new World(scratch.Journal);
        Expect(reopened, "enter 1 10 1", "OK 2");
        // Both request 1 and the automatic charge for generation 1 survive replay.
        Expect(reopened, "trial-action 1 2 0 1 accept 10", "OK 1 0 0");
        Check.Equal(70UL, reopened.Balance(1, 2));
    }

    [Test]
    public static void DelayedNoticeChecksOriginalSessionAtDelivery()
    {
        using var scratch = new Scratch();
        using var scene = new World(scratch.Journal);
        var timers = new SceneTimers(KeyIndex.Registered(Check.ResourceRoot, 23));
        Check.True(timers.StartWashi(0).HasValue);
        for (ulong id = 1; id <= 2; id++)
        {
            Expect(scene, $"create {id} {10 + id} 0 0 {Starter}");
            Expect(scene, $"enter {id} {10 + id} 0", "OK 1");
            Check.True(timers.EnterWashi(599000, id, 1).HasValue);
        }
        var frame = new WorldClock().Advance(600000, false, false, 599960, null);
        Check.Equal("1 2=insufficient_bound 3=insufficient_bound", string.Join(" ", timers.Poll(600000, frame, scene, 50)));
        Expect(scene, "leave 1 1");
        Expect(scene, "enter 1 11 1", "OK 2");
        Check.Equal(0, timers.Poll(601999, frame, scene, 50).Count);
        Check.True(!timers.DrainMessages().Any());
        Check.Equal("4=player_unavailable 5=notice", string.Join(" ", timers.Poll(602000, frame, scene, 50)));
        Check.Equal(new SceneMessage(2, 1, 198, 50), timers.DrainMessages().Single());
    }

    [Test]
    public static void FullBagPreservesDropUntilASlotIsAvailable()
    {
        using var scratch = new Scratch();
        using var scene = new World(scratch.Journal);
        Expect(scene, "define-skill 1 8 8 1 3");
        Expect(scene, Create);
        Expect(scene, "enter 1 10 0", "OK 1");
        int revision = 0;
        void Apply(string action)
        {
            Expect(scene, $"trial-action 1 1 {revision} {revision + 1} {action}", $"OK {revision + 1} 0 0");
            revision++;
        }

        const int last = 32;
        Expect(scene, "bag-capacity 1 1", $"OK {last}");
        for (int id = 1; id <= last; id++)
        {
            Expect(scene, $"define-quest {id} 0 0 0 {300 + id} {400 + id} 1 0");
            Expect(scene, $"spawn {id} {300 + id} 0 0 1");
            Apply($"accept {id}");
            Apply($"cast 1 {id}");
            if (id < last) Apply($"pickup {id}");
        }
        long before = scratch.Length;
        Expect(scene, $"trial-action 1 1 {revision} {revision + 1} pickup {last}", "ERR trial:InventoryFull");
        Check.Equal(before, scratch.Length);
        Expect(scene, $"quest 1 1 {last}", "OK DropAvailable");
        Expect(scene, $"monster {last}", "OK 0 1");
        Apply("turn-in 1");
        Apply($"pickup {last}");
        Expect(scene, $"quest 1 1 {last}", "OK Ready");
        Expect(scene, $"monster {last}", "OK 0 none");
    }
}
