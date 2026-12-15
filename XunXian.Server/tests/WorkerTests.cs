using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text;

namespace Server;

public static class WorkerTests
{
    private sealed class Scratch : IDisposable
    {
        public string FileName { get; }

        public Scratch(string label)
        {
            FileName = Path.Combine(Path.GetTempPath(), $"world-worker-{label}-{Environment.ProcessId}.bin");
            using var file = File.Open(FileName, FileMode.CreateNew, FileAccess.Write);
        }

        public void Dispose() => File.Delete(FileName);
    }

    private static Process StartWorker(string path, bool realtime = false)
    {
        var start = new ProcessStartInfo(Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet")
        {
            UseShellExecute = false,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = !realtime,
            StandardInputEncoding = new UTF8Encoding(false),
            StandardOutputEncoding = new UTF8Encoding(false, true),
            ArgumentList = { typeof(Program).Assembly.Location, "worker", path, "8" }
        };
        if (realtime) start.ArgumentList.Add("--realtime");
        return Process.Start(start) ?? throw new InvalidOperationException("Could not start worker");
    }

    private static List<string> RunWorker(string path, string input)
    {
        using var child = StartWorker(path);
        var stdout = child.StandardOutput.ReadToEndAsync();
        var stderr = child.StandardError.ReadToEndAsync();
        child.StandardInput.Write(input);
        child.StandardInput.Close();
        child.WaitForExit();
        var error = stderr.GetAwaiter().GetResult();
        if (child.ExitCode != 0) throw new InvalidOperationException($"Worker exited with {child.ExitCode}: {error}");

        using var reader = new StringReader(stdout.GetAwaiter().GetResult());
        var lines = new List<string>();
        while (reader.ReadLine() is string line) lines.Add(line);
        return lines;
    }

    private static void Verify(Scratch file, params (string Request, string Expected)[] steps)
    {
        var input = new StringBuilder();
        foreach (var step in steps) input.Append(step.Request).Append('\n');
        var lines = RunWorker(file.FileName, input.ToString());
        Check.Equal(steps.Length + 1, lines.Count);
        Check.Equal("READY 1", lines[0]);
        for (int i = 0; i < steps.Length; i++)
        {
            var (request, expected) = steps[i];
            Check.Equal($"{request} => {expected}", $"{request} => {lines[i + 1]}");
        }
    }

    [Test]
    public static void process_runs_fresh_trial_and_recovers_player_and_world_state()
    {
        using var file = new Scratch("trial");
        Verify(file,
            ("define-quest 10 0 0 0 0 0 0 17", "OK"),
            ("define-quest 11 10 0 0 120 121 37 0", "OK"),
            ("define-skill 1 8 8 19 3", "OK"),
            ("spawn 26 120 6 0 33", "OK"),
            ("create 1 10 0 0 7 8 100 60 75 12 101 5 102 103 2 25", "OK"),
            ("create 2 20 1 0 7 8 100 60 75 12 101 5 102 103 2 25", "OK"),
            ("create 3 30 100 0 7 8 100 60 75 12 101 5 102 103 2 25", "OK"),
            ("preview 1 10", "OK 7 8 0 0"),
            ("preview 1 11", "ERR world:WrongAccount"),
            ("enter 1 20 0", "ERR world:WrongAccount"),
            ("enter 1 10 0", "OK 1"),
            ("enter 2 20 0", "OK 1"),
            ("enter 3 30 0", "OK 1"),
            ("role 1 1", "OK 0 0 0 1 60 75 17 0 0 100 75"),
            ("nearby 1 1", "OK 1:0:0:7:8:1:101:102 2:1:0:7:8:1:101:102"),
            ("expression 1 1 77", "OK 1 77 1 2"),
            ("expression 1 1 0", "ERR world:InvalidExpression"),
            ("leave 2 1 extra", "ERR malformed"),
            ("expression 1 1 77", "OK 1 77 1 2"),
            ("leave 2 1", "OK"),
            ("expression 1 1 77", "OK 1 77 1"),
            ("role-action 1 1 0 1 outfit 0", "OK 1 0 0"),
            ("nearby 1 1", "OK 1:0:0:7:8:1:101:0"),
            ("role-action 1 1 1 2 bag-move weapon 1", "OK 2 0 0"),
            ("role 1 1", "OK 2 0 0 1 60 75 12 0 0 100 75"),
            ("role-action 1 1 2 3 use 0", "OK 3 0 0"),
            ("role-action 1 1 3 4 bag-move 1 weapon", "OK 4 0 0"),
            ("trial-action 1 1 4 5 accept 11", "ERR trial:UnmetPrerequisite"),
            ("trial-action 1 1 4 5 accept 10", "OK 5 0 0"),
            ("trial-action 1 1 5 6 turn-in 10", "OK 6 0 0"),
            ("trial-action 1 1 6 7 accept 11", "OK 7 0 0"),
            ("trial-action 1 1 7 8 cast 1 26", "OK 8 0 0"),
            ("monster 26", "OK 13 none"),
            ("trial-action 1 1 8 9 cast 1 26", "OK 9 0 0"),
            ("monster 26", "OK 0 1"),
            ("respawn 26 0", "ERR trial:DropStillReserved"),
            ("move 1 1 9 10 6 0", "OK 10 6 0"),
            ("trial-action 1 1 10 11 pickup 26", "OK 11 6 0"),
            ("quest 1 1 11", "OK Ready"));

        Verify(file,
            ("role 1 1", "ERR world:StaleSession"),
            ("preview 1 10", "OK 7 8 1 1"),
            ("enter 1 10 1", "OK 2"),
            ("expression 1 1 77", "ERR world:StaleSession"),
            ("bag 1 2", "OK 0:103:1:consumable 1:121:1:quest-11 weapon:101:1:weapon outfit:102:1:outfit"),
            ("nearby 1 2", "OK 1:6:0:7:8:1:101:0"),
            ("move 1 2 11 12 0 0", "OK 12 0 0"),
            ("trial-action 1 2 12 13 turn-in 11", "OK 13 0 0"),
            ("trial-action 1 2 12 13 turn-in 11", "OK 13 0 0"),
            ("quest 1 2 11", "OK Complete"),
            ("role 1 2", "OK 13 0 0 1 85 37 17 37 17 100 75"),
            ("monster 26", "OK 0 none"));
    }

    [Test]
    public static void timers_wait_for_simulation_and_dispatch_once_in_deadline_order()
    {
        using var file = new Scratch("timers");
        Verify(file,
            ("scene-timer 0 2", "OK 1 80"),
            ("scene-timer 0 1", "OK 2 40"),
            ("scene-timer 0 1", "OK 3 40"),
            ("world-step 80 0 1 0 -", "OK advanced 80 2 0 2 0"),
            ("world-step 120 0 0 - -", "OK advanced 120 1 1 3 1 2 3 1"),
            ("world-step 160 0 0 - -", "OK advanced 160 1 1 4 2"));
    }

    [Test]
    public static void realtime_dispatches_while_input_is_incomplete()
    {
        using var file = new Scratch("live");
        using var child = StartWorker(file.FileName, realtime: true);
        string Next() => child.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(5))
            .GetAwaiter().GetResult() ?? throw new EndOfStreamException();

        try
        {
            Check.Equal("READY 2", Next());
            child.StandardInput.Write("scene-timer 1\nworld-ste");
            child.StandardInput.Flush();
            Check.True(Next().StartsWith("OK 1 ", StringComparison.Ordinal));
            Check.Equal("EVENT timer 1", Next());
            child.StandardInput.Write("p 0 0 0 - -\n");
            child.StandardInput.Flush();
            Check.Equal("ERR malformed", Next());
            child.StandardInput.Close();
            child.WaitForExit();
            Check.Equal(0, child.ExitCode);
        }
        finally
        {
            if (!child.HasExited)
            {
                child.Kill();
                child.WaitForExit();
            }
        }
    }

    [Test]
    public static void temporary_scene_writes_follow_dispatch_order()
    {
        using var file = new Scratch("scene-word");
        Verify(file,
            ("scene-write 0 1 100 4", "ERR malformed"),
            ("scene-write 0 1 99 4", "OK 1 40"),
            ("scene-write 0 1 99 -1", "OK 2 40"),
            ("scene-word 99", "OK 0"),
            ("world-step 40 0 0 0 -", "OK advanced 40 1 1 1 1 1 2"),
            ("scene-word 99", "OK 4294967295"));

        Verify(file,
            ("scene-word 99", "OK 0"));
    }

    [Test]
    public static void world_clock_is_local_to_the_process()
    {
        using var file = new Scratch("clock");
        Verify(file,
            ("world-step 100 1 0 - -", "OK stopped - 0 0 0 0"),
            ("world-step 100 0 0 - -", "OK clock_initialized 100 0 0 0 0"),
            ("world-step 180 0 1 - -", "OK advanced 180 2 0 2 0"),
            ("world-step 1180 0 0 - 4294967296", "ERR malformed"),
            ("world-step 1180 0 0 - 1181", "OK catchup_capped 1181 11 11 13 11"),
            ("world-step 2182 0 0 - -", "OK clock_resynchronized 2222 1 1 14 12"));

        Verify(file,
            ("world-step 0 0 0 - -", "OK clock_initialized 0 0 0 0 0"));
    }

    [Test]
    public static void bad_framing_ends_the_pipe_without_committing_the_trailing_command()
    {
        using var file = new Scratch("framing");
        var input = new string('x', 1100) + "\ndefine-skill 1 8 8 19 3\n";
        var lines = RunWorker(file.FileName, input);
        Check.Equal(2, lines.Count);
        Check.Equal("READY 1", lines[0]);
        Check.Equal("ERR framing", lines[1]);
        Verify(file,
            ("define-skill 1 8 8 19 3", "OK"));
    }

    [Test]
    public static void ordinary_sword_damage_and_method_roll_match_native_integer_cutoffs()
    {
        using var file = new Scratch("physical-impact");
        Verify(file,
            // NPC method 121631 has a 99999 base on both channels.
            ("physical-noncritical 120 100 99999 100 0 95 24", "OK 100119"),
            ("spell-noncritical 120 100 99999 100 100 0 95 6", "OK 100119"),
            ("physical-noncritical 8 100 13 85 3 1 11", "OK 18"),
            ("physical-noncritical 8 102 13 85 3 1 11", "OK 18"),
            ("physical-noncritical 8 103 13 85 3 1 11", "OK 19"),
            ("physical-noncritical 8 117 13 85 3 1 11", "OK 19"),
            ("physical-noncritical 8 118 13 85 3 1 11", "OK 20"),
            ("physical-noncritical 8 119 13 85 3 1 11", "OK 20"),
            ("spell-noncritical 1 60 22 100 100 1 1 3", "OK 21"),
            ("spell-noncritical 1 60 22 104 100 1 1 3", "OK 21"),
            ("spell-noncritical 1 60 22 105 100 1 1 3", "OK 22"),
            ("spell-noncritical 1 60 22 110 100 1 1 3", "OK 23"),
            ("spell-noncritical 1 60 22 119 100 1 1 3", "OK 24"),
            ("spell-noncritical 1 20 0 119 100 1 1 3", "OK 0"),
            ("spell-noncritical 3 55 25 107 130 0 1 3", "OK 35"),
            ("cast-method-jump 123459876 0", "OK 0"),
            ("cast-method-jump 123459876 100", "OK 1"),
            ("cast-method-jump 0 2", "OK 0"),
            ("cast-method-jump 69 2", "OK 0"),
            ("cast-method-jump 7795 1", "OK 1"),
            ("cast-method-jump 4642 1", "OK 0"),
            ("cast-method-jump 14863 2", "OK 1"),
            ("cast-method-jump 3726 2", "OK 0"),
            ("cast-method-jump -1 2", "ERR malformed"));
    }

    [Test]
    public static void shared_fight_threats_clear_on_the_exact_instance_death_and_leave()
    {
        using var file = new Scratch("fight-threats");
        Verify(file,
            ("create-positioned 1 10 0 0 0", "OK"),
            ("create-positioned 2 20 1 0 0", "OK"),
            ("enter 1 10 0", "OK 1"),
            ("enter 2 20 0", "OK 1"),
            ("settle-fight 1 1", "OK 0"),
            ("fight-hit 1 1 26 4 1", "OK"),
            ("fight-hit 2 1 26 4 1", "OK"),
            ("fight-hit 2 1 27 1 1", "OK"),
            ("settle-fight 1 1", "OK 1"),
            ("fight-hit 2 1 26 3 0", "OK"),
            ("settle-fight 1 1", "OK 1"),
            ("fight-hit 2 1 26 4 0", "OK"),
            ("settle-fight 1 1", "OK 0"),
            ("settle-fight 2 1", "OK 1"),
            ("fight-hit 2 1 27 1 0", "OK"),
            ("settle-fight 2 1", "OK 0"),
            ("fight-hit 1 1 28 0 1", "OK"),
            ("enter 1 10 1", "OK 2"),
            ("fight-hit 1 1 28 0 1", "ERR world:StaleSession"),
            ("settle-fight 1 2", "OK 0"));
    }

    [Test]
    public static void placed_players_participate_in_expression_visibility_without_a_role_profile()
    {
        using var file = new Scratch("positioned-expression");
        Verify(file,
            ("create-positioned 1 10 0 0 0", "OK"),
            ("create-positioned 2 20 7.99 4 0", "OK"),
            ("create-positioned 3 30 8.1 4 0", "OK"),
            ("enter 1 10 0", "OK 1"),
            ("enter 2 20 0", "OK 1"),
            ("enter 3 30 0", "OK 1"),
            ("expression 1 1 19", "OK 1 19 1 2"),
            ("leave 2 1", "OK"),
            ("expression 2 1 19", "ERR world:StaleSession"),
            ("expression 1 1 19", "OK 1 19 1"));
    }

    [Test]
    public static void precise_position_uses_the_authenticated_owner_and_survives_a_new_process()
    {
        using var file = new Scratch("position3");
        Verify(file,
            ("create-positioned 1 10 10.125 3.5 -4.75", "OK"),
            ("position3 1 11", "ERR world:WrongAccount"),
            ("position3 1 10", "OK 0 0 10.125 3.5 -4.75"),
            ("enter 1 10 0", "OK 1"),
            ("move3 1 1 0 1 10.25 NaN -4.875", "ERR world:InvalidPosition"),
            ("move3 1 1 0 1 10.25 3.5625 -4.875", "OK 1 10.25 3.5625 -4.875"),
            ("move3 1 1 0 1 10.25 3.5625 -4.875", "OK 1 10.25 3.5625 -4.875"),
            ("move3 1 1 0 1 10.25 3.5 -4.875", "ERR world:OperationConflict"));

        Verify(file,
            ("position3 1 10", "OK 1 1 10.25 3.5625 -4.875"),
            ("enter 1 10 1", "OK 2"),
            ("leave 1 1", "ERR world:StaleSession"),
            ("move3 1 1 1 2 10.125 3.5 -4.75", "ERR world:StaleSession"),
            ("position3 1 10", "OK 2 1 10.25 3.5625 -4.875"));
    }

    [Test]
    public static void windup_cancels_on_movement_but_released_cast_keeps_its_deadline()
    {
        using var file = new Scratch("cast-stages");
        Verify(file,
            ("define-skill 1 8 8 19 3", "OK"),
            ("define-cast-timing 1 8 14 300", "OK"),
            ("spawn 26 120 7 0 20", "OK"),
            ("spawn 27 120 7 0 20", "OK"),
            ("create 1 10 0 0 7 8 100 60 75 12 101 5 102 103 2 25", "OK"),
            ("enter 1 10 0", "OK 1"),
            ("move3 1 1 0 1 0.698085 4 0", "OK 1 0.698085 4 0"),
            ("trial-action 1 1 1 2 cast 1 26", "ERR trial:TimedCastRequired"),
            ("cast-action 1 1 1 2 start 1 26 100", "OK 2 1 0"),
            ("cast-schedule 1 1", "OK 100 2:114:108"),
            ("cast-action 1 1 2 3 pay 2 107", "ERR trial:StepTooEarly"),
            ("cast-action 1 1 2 3 release 2 113", "ERR trial:StepTooEarly"),
            ("move3 1 1 2 3 0.698085 4 0", "OK 3 0.698085 4 0"),
            ("cast-action 1 1 3 4 release 2 114", "ERR trial:CastUnavailable"),
            ("cast-action 1 1 3 4 start 1 26 101", "OK 4 1 0"),
            ("cast-action 1 1 4 5 release 4 115", "ERR trial:CostNotPaid"),
            ("cast-action 1 1 4 5 pay 4 110", "OK 5 1 0"),
            ("cast-schedule 1 1", "OK 110 4:116:paid"),
            ("cast-action 1 1 5 6 pay 4 110", "ERR trial:CostAlreadyPaid"),
            ("role 1 1", "OK 5 1 0 1 60 56 17 0 0 100 75"),
            ("monster 26", "OK 20 none"),
            ("cast-action 1 1 5 6 release 4 115", "ERR trial:StepTooEarly"),
            ("cast-action 1 1 5 6 release 4 116", "OK 6 1 0"),
            ("cast-schedule 1 1", "OK 116 none 4:137"),
            ("cast-action 1 1 6 7 start 1 27 117", "OK 7 1 0"),
            ("move 1 1 7 8 40 40", "OK 8 40 40"),
            ("cast-schedule 1 1", "OK 117 none 4:137"),
            ("cast-action 1 1 8 9 impact 4 136", "ERR trial:StepTooEarly"));

        Verify(file,
            ("enter 1 10 1", "OK 2"),
            ("cast-schedule 1 2", "OK 117 none 4:137"),
            ("cast-action 1 1 8 9 impact 4 137", "ERR world:StaleSession"),
            ("cast-action 1 2 8 9 impact 4 137", "OK 9 40 40"),
            ("cast-action 1 2 8 9 impact 4 137", "OK 9 40 40"),
            ("cast-action 1 2 9 10 impact 4 138", "ERR trial:CastUnavailable"),
            ("monster 26", "OK 0 none"),
            ("monster 27", "OK 20 none"),
            ("role 1 2", "OK 9 40 40 1 60 56 17 0 0 100 75"));
    }

    [Test]
    public static void ground_cast_uses_exact_coordinates_actor_sizes_and_delivery_speed()
    {
        using var file = new Scratch("ground-cast");
        Verify(file,
            ("ground-cast 0 0 2 0 0.25 0.25 1.5 0", "OK 1 0"),
            ("ground-cast 0 0 2.01 0 0.25 0.25 1.5 0", "OK 0 0"),
            ("ground-cast 0 0 6.301915 0 0 0 8 0.3", "OK 1 21"),
            ("ground-cast 0 0 0.29 0 0 0 1 0.3", "OK 1 1"),
            ("ground-cast 0 0 NaN 0 0 0 1 0", "ERR malformed"));
    }

    [Test]
    public static void melee_release_applies_once_without_a_projectile_or_a_quest_prerequisite()
    {
        using var file = new Scratch("melee-release");
        Verify(file,
            ("define-quest 2401 0 0 0 120 880 50 0", "OK"),
            ("define-skill 3001 3 2 0 3", "OK"),
            ("define-cast-timing 3001 0 10 0 1500", "OK"),
            ("spawn3 26 120 1.4 4 0 20", "OK"),
            ("create 1 10 0 0 1 3 100 60 75 12 101 5 102 103 2 25", "OK"),
            ("enter 1 10 0", "OK 1"),
            ("cast-action 1 1 0 1 start 3001 26 100", "OK 1 0 0"),
            ("cast-action 1 1 1 2 pay 1 100", "OK 2 0 0"),
            ("cast-action 1 1 2 3 release 1 109", "ERR trial:StepTooEarly"),
            ("move3 1 1 2 3 0.1 4 0", "OK 3 0.1 4 0"),
            ("cast-action 1 1 3 4 release 1 110", "ERR trial:CastUnavailable"),
            ("monster 26", "OK 20 none"),
            ("cast-action 1 1 3 4 start 3001 26 110", "OK 4 0 0"),
            ("cast-action 1 1 4 5 pay 4 110", "OK 5 0 0"),
            ("cast-action 1 1 5 6 release 4 120", "OK 6 0 0"),
            ("cast-action 1 1 5 6 release 4 120", "OK 6 0 0"),
            ("cast-schedule 1 1", "OK 120 none"),
            ("cast-action 1 1 6 7 impact 4 120", "ERR trial:CastUnavailable"),
            ("monster 26", "OK 0 none"),
            ("quest 1 1 2401", "OK absent"));

        Verify(file,
            ("enter 1 10 1", "OK 2"),
            ("cast-schedule 1 2", "OK 120 none"),
            ("monster 26", "OK 0 none"));
    }

    [Test]
    public static void exact_target_position_and_instance_survive_worker_recovery()
    {
        using var file = new Scratch("monster-generation");
        Verify(file,
            ("define-skill 1 8 1 5 3", "OK"),
            ("define-cast-timing 1 1 2 300 1100", "OK"),
            ("spawn3 26 120 1.51 4 0 20", "OK"),
            ("spawn3 27 120 1.61 4 0 20", "OK"),
            ("respawn 26 0", "ERR trial:MonsterStillAlive"),
            ("create 1 10 0 0 7 8 100 60 75 12 101 5 102 103 2 25", "OK"),
            ("enter 1 10 0", "OK 1"),
            ("move3 1 1 0 1 0.49 4 0", "OK 1 0.49 4 0"),
            ("cast-action 1 1 1 2 start 1 27 100", "ERR trial:OutOfRange"),
            ("cast-action 1 1 1 2 start 1 26 100", "OK 2 0 0"),
            ("cast-action 1 1 2 3 pay 2 101", "OK 3 0 0"),
            ("cast-action 1 1 3 4 release 2 102", "OK 4 0 0"),
            ("cast-schedule 1 1", "OK 102 none 2:105"),
            ("move3 1 1 4 5 1.51 4 0", "OK 5 1.51 4 0"),
            ("cast-action 1 1 5 6 start 1 26 102", "OK 6 2 0"),
            ("cast-action 1 1 6 7 pay 6 103", "OK 7 2 0"),
            ("cast-action 1 1 7 8 release 6 104", "OK 8 2 0"),
            ("cast-action 1 1 8 9 impact 6 105", "OK 9 2 0"),
            ("monster-state 26", "OK 0 0 none 1.51 4 0"),
            ("respawn 26 0", "OK"),
            ("respawn 26 0", "ERR trial:MonsterGenerationChanged"));

        Verify(file,
            ("enter 1 10 1", "OK 2"),
            ("cast-action 1 2 9 10 impact 2 105", "OK 10 2 0"),
            ("cast-action 1 2 9 10 impact 2 105", "OK 10 2 0"),
            ("cast-schedule 1 2", "OK 105 none"),
            ("monster-state 26", "OK 1 20 none 1.51 4 0"));
    }

    [Test]
    public static void experience_item_applies_only_supported_awards_without_mutating_the_journal()
    {
        using var file = new Scratch("experience-item");
        Verify(file,
            ("prepare-experience-item 50 500 1000000 800 1 0", "OK 550 0"),
            ("prepare-experience-item 0 500 1000000 800 2 1", "OK 500 2"),
            ("prepare-experience-item 300 500 1000000 800 1 0", "OK none"),
            ("prepare-experience-item 0 500 500 800 1 0", "OK none"),
            ("prepare-experience-item 0 500 1000000 800 0 0", "OK none"),
            ("prepare-experience-item 2147483600 500 1000000 2147483647 1 0", "OK none"));
        Check.Equal(8L, new FileInfo(file.FileName).Length);
    }

    [Test]
    public static void shared_skill_requires_the_configured_role_to_have_learned_it()
    {
        using var file = new Scratch("shared-skill");
        Verify(file,
            ("define-skill 3001 0 2 0 3", "OK"),
            ("spawn 26 120 0 0 100", "OK"),
            ("define-loadout 3 0 0 12 0 1 0 1 0 1 3 110 110 60 12 0 0 0 0 0 0", "OK"),
            ("define-loadout 4 0 0 12 0 1 0 1 0 1 4 110 110 60 12 0 0 0 0 0 0", "OK"),
            ("define-loadout 5 0 0 12 0 1 0 1 0 1 5 110 110 60 12 0 0 0 0 0 0", "OK"),
            ("loadout-item 3 0 passive 12232 1 0 0 0 0", "OK"),
            ("loadout-item 4 0 passive 12232 1 0 0 0 0", "OK"),
            ("loadout-item 5 0 passive 12232 1 0 0 0 0", "OK"),
            ("loadout-skill 3 3001", "OK"),
            ("loadout-skill 4 3001", "OK"),
            ("loadout-skill 5 4007", "OK"),
            ("create-configured 1 10 3", "OK"),
            ("create-configured 2 20 4", "OK"),
            ("create-configured 3 30 5", "OK"),
            ("create 4 40 0 0 1 3 100 60 75 12 101 5 102 103 2 25", "OK"),
            ("enter 1 10 0", "OK 1"),
            ("enter 2 20 0", "OK 1"),
            ("enter 3 30 0", "OK 1"),
            ("enter 4 40 0", "OK 1"),
            ("trial-action 1 1 0 1 cast 3001 26", "OK 1 0 0"),
            ("trial-action 2 1 0 1 cast 3001 26", "OK 1 0 0"),
            ("trial-action 3 1 0 1 cast 3001 26", "ERR trial:SkillUnavailable"),
            ("trial-action 4 1 0 1 cast 3001 26", "ERR trial:SkillUnavailable"),
            ("monster 26", "OK 70 none"));

        Verify(file,
            ("monster 26", "OK 70 none"));
    }

    [Test]
    public static void configured_start_resumes_partial_loadout_and_keeps_first_entry_results()
    {
        using var file = new Scratch("loadout");
        const string header = "define-loadout 1 23 45 12 1 3 2 1 1 7 8 100 60 75 12 101 5 102 0 0 0";
        Verify(file,
            (header, "OK"),
            ("loadout-item 1 weapon weapon 101 1 20 25 1 0", "OK"),
            ("loadout-attribute 1 20 -5", "OK"),
            ("create-configured 1 10 1", "ERR loadout:Incomplete"));

        Verify(file,
            (header, "OK"),
            ("loadout-item 1 weapon weapon 101 1 20 25 1 0", "OK"),
            ("loadout-item 1 weapon weapon 104 1 20 25 1 0", "ERR loadout:ConflictingEntry"),
            ("loadout-item 1 outfit outfit 102 1 0 0 1 1", "OK"),
            ("loadout-item 1 12 passive 110 1 0 0 0 0", "ERR loadout:InvalidEntry"),
            ("loadout-item 1 equip-600 equip-600 110 1 1 2 0 0", "OK"),
            ("loadout-attribute 1 21 65535", "OK"),
            ("loadout-skill 1 9", "OK"),
            ("loadout-shortcut 1 2 2 9", "OK"),
            ("create-configured 1 10 1", "ERR loadout:Incomplete"),
            ("loadout-spawn 1 23.25 NaN 45.125", "ERR loadout:InvalidEntry"),
            ("loadout-spawn 1 24.25 9.5 45.125", "ERR loadout:InvalidEntry"),
            ("loadout-spawn 1 23.25 9.5 45.125", "OK"),
            ("create-configured 1 10 1", "OK"),
            ("preview 1 10", "OK 7 8 0 0"));

        Verify(file,
            ("enter 1 10 0", "OK 1"),
            ("role 1 1", "OK 0 23 45 1 60 75 17 0 0 100 75"),
            ("bag-capacity 1 1", "OK 12"),
            ("spawn-anchor 1 1", "OK 23.25 9.5 45.125"),
            ("attributes 1 1", "OK 20:-5 21:65535"),
            ("skills 1 1", "OK 9"),
            ("shortcuts 1 1", "OK 2:2:9"),
            ("item 1 1 outfit", "OK 102 1 0 0 1 1"),
            ("define-skill 8 8 10 1 2", "OK"),
            ("spawn 1 7 23 45 2", "OK"),
            ("trial-action 1 1 0 1 cast 8 1", "ERR trial:SkillUnavailable"),
            ("role-action 1 1 0 1 bag-move equip-600 12", "ERR role:InvalidSlot"),
            ("role-action 1 1 0 1 bag-move equip-600 0", "OK 1 23 45"));

        Verify(file,
            ("enter 1 10 1", "OK 2"),
            ("bag 1 2", "OK 0:110:1:equip-600 weapon:101:1:weapon outfit:102:1:outfit"),
            ("item 1 2 0", "OK 110 1 1 2 0 0"),
            ("item 1 2 equip-600", "ERR role:EmptySlot"),
            ("spawn-anchor 1 2", "OK 23.25 9.5 45.125"));
    }
}
