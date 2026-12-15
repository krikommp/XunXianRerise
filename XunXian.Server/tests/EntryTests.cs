using System.Diagnostics;
using System.Text;

namespace Server;

public static class EntryTests
{
    private sealed class Scratch : IDisposable
    {
        public string Root { get; } = Directory.CreateTempSubdirectory("world-entry-").FullName;
        public string FilePath(string name) => Path.Combine(Root, name);
        public void Write(string name, string text) => File.WriteAllText(FilePath(name), text);
        public void Dispose() => Directory.Delete(Root, true);
    }

    private sealed class Child : IDisposable
    {
        private readonly Process process;
        private readonly Task<string> errors;

        public Child(Scratch scratch, bool realtime, string? root = null, string? table = null)
        {
            var start = new ProcessStartInfo(Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet")
            {
                UseShellExecute = false,
                RedirectStandardInput = true,
                RedirectStandardOutput = true,
                RedirectStandardError = true,
                StandardInputEncoding = new UTF8Encoding(false),
                StandardOutputEncoding = new UTF8Encoding(false, true),
                ArgumentList = { typeof(Realtime).Assembly.Location, realtime ? "realtime" : "worker", scratch.FilePath("live.bin"), "8" }
            };
            foreach (string name in new[] { "XX_ENTRY_TABLE", "XX_RESOURCE_ROOT", "XX_SCENE_ID" })
                start.Environment.Remove(name);
            if (realtime) start.Environment["XX_SCENE_ID"] = "71";
            if (root != null) start.Environment["XX_RESOURCE_ROOT"] = root;
            if (table != null) start.Environment["XX_ENTRY_TABLE"] = table;
            process = Process.Start(start) ?? throw new InvalidOperationException("Could not start server");
            errors = process.StandardError.ReadToEndAsync();
        }

        public void Send(string line) => process.StandardInput.Write(line + "\n");
        public string Next() => process.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(6))
            .GetAwaiter().GetResult() ?? throw new EndOfStreamException();

        public void Finish(string? expectedError = null)
        {
            process.StandardInput.Close();
            Check.True(process.WaitForExit(6000));
            string error = errors.GetAwaiter().GetResult();
            if (expectedError != null)
            {
                Check.True(process.ExitCode != 0);
                Check.True(error.Contains(expectedError));
                return;
            }
            if (process.ExitCode != 0) throw new InvalidOperationException(error);
            Check.Equal("", process.StandardOutput.ReadToEnd());
        }

        public void Dispose()
        {
            if (!process.HasExited)
            {
                process.Kill();
                process.WaitForExit();
            }
            process.Dispose();
        }
    }

    private static void Verify(string table, params (string Request, string Expected)[] steps)
    {
        using var scratch = new Scratch();
        scratch.Write("live.bin", "");
        scratch.Write("entry.tsv", table);
        using var child = table.Length == 0
            ? new Child(scratch, false, root: Check.ResourceRoot)
            : new Child(scratch, false, table: scratch.FilePath("entry.tsv"));
        Check.Equal("READY 1", child.Next());
        child.Send("create-positioned 1 10 0 0 0");
        Check.Equal("OK", child.Next());
        child.Send("enter 1 10 0");
        Check.Equal("OK 1", child.Next());
        foreach (var (request, expected) in steps)
        {
            child.Send(request);
            Check.Equal(expected, child.Next());
        }
        child.Finish();
    }

    private static void WashiFixture(Scratch scratch, int fee, int enabled)
    {
        scratch.Write("index_list.txt", "header\ndef\t23\tdef\t0\t0\t0\t3\nscene\t123\tscene\t1\t0\t0\t1\nscript\t149\tscript\t0\t0\t1\t0*3\n");
        scratch.Write("def.txt", $"481\t{fee}\n");
        scratch.Write("scene.txt", $"map\t71{new string('\t', 30)}washi\n");
        scratch.Write("script.txt", $"79\t0\tc_washi{new string('\t', 26)}1\t{enabled}\n");
    }

    [Test]
    public static void realtime_washi_schedules_on_successful_enter()
    {
        using var scratch = new Scratch();
        WashiFixture(scratch, 50, 0);
        using (var rejected = new Child(scratch, true, scratch.Root))
            rejected.Finish("binding mismatch in table 149, key 79, column 29");
        WashiFixture(scratch, 50, 1);
        using var child = new Child(scratch, true, scratch.Root);
        child.Send("create-positioned 1 10 0 0 0");
        child.Send("enter 1 20 0");
        child.Send("enter 1 10 0");
        foreach (string expected in new[] { "READY 2", "OK", "ERR world:WrongAccount", "OK 1", "EVENT timer 2=flag_not_enabled" })
            Check.Equal(expected, child.Next());
        child.Finish();
    }

    [Test]
    public static void realtime_messages_and_reopened_balances()
    {
        using var scratch = new Scratch();
        WashiFixture(scratch, 37, 1);
        using (var child = new Child(scratch, true, scratch.Root))
        {
            child.Send("define-quest 10 0 0 0 0 0 0 120");
            child.Send("create 1 10 0 0 7 8 100 60 75 12 101 5 102 103 2 25");
            child.Send("create 2 20 0 0 7 8 100 60 75 12 101 5 102 103 2 25");
            child.Send("scene-write 0 1 999");
            child.Send("enter 1 10 0");
            child.Send("enter 2 20 0");
            child.Send("trial-action 1 1 0 1 accept 10");
            child.Send("trial-action 1 1 1 2 turn-in 10");
            var messages = new List<string>();
            for (int i = 0; i < 15; i++)
            {
                string line = child.Next();
                Check.True(!line.StartsWith("ERR"));
                if (line.StartsWith("EVENT message ")) messages.Add(line);
            }
            Check.Equal(2, messages.Count);
            Check.Equal("EVENT message 1 1 196 37", messages[0]);
            Check.Equal("EVENT message 2 1 198 37", messages[1]);
            child.Finish();
        }
        using var restart = new Child(scratch, false);
        restart.Send("enter 1 10 1");
        restart.Send("role 1 2");
        restart.Send("enter 2 20 1");
        restart.Send("role 2 2");
        Check.Equal("READY 1", restart.Next());
        Check.Equal("OK 2", restart.Next());
        Check.Equal("OK 3 0 0 1 60 75 17 0 83 100 75", restart.Next());
        Check.Equal("OK 2", restart.Next());
        Check.Equal("OK 0 0 0 1 60 75 17 0 0 100 75", restart.Next());
        restart.Finish();
    }

    [Test]
    public static void wrapping_samples_and_backward_ticks()
    {
        var clock = new WorldClock();
        var frame = clock.Advance(20, false, false, uint.MaxValue - 19, null);
        Check.Equal<uint?>(20, frame.Tick);
        Check.Equal(1u, frame.Steps);
        Check.Equal("waiting", clock.Advance(19, false, false, null, null).State);
        Check.Equal(2ul, clock.Advance(60, false, false, null, null).TotalSteps);
    }

    [Test]
    public static void registered_definition_snapshot()
    {
        string root = Check.ResourceRoot;
        Check.True(KeyIndex.Registered(root, 23).Unique(275));
        Check.True(KeyIndex.RegisteredField(root, 23, 481, 1)!.AsSpan().SequenceEqual("50"u8));
        try { KeyIndex.Registered(root, -1); }
        catch (FileNotFoundException) { return; }
        throw new Exception("Unregistered table was accepted");
    }

    [Test]
    public static void registered_merges_keys_but_skips_each_members_prefix()
    {
        using var scratch = new Scratch();
        scratch.Write("index_list.txt", "header\nrow\t41\t/a*/b*c\t1\t1\t0\t1*0\n");
        scratch.Write("a.txt", "x\t3\nx\t1\nx\t7");
        scratch.Write("b.txt", "\"x\ny\"\t1\nx\t2\nx\t+07\nx\t8\nx\t8");
        scratch.Write("c.txt", "x\t2\nx\t3\nx\t7");
        var index = KeyIndex.Registered(scratch.Root, 41);
        foreach (int key in new[] { 1, 2, 3 }) Check.True(index.Unique(key));
        Check.True(index.Duplicate(7));
        Check.True(index.Duplicate(8));
    }

    [Test]
    public static void registered_field_requires_one_record_even_when_a_duplicate_lacks_the_column()
    {
        using var scratch = new Scratch();
        scratch.Write("index_list.txt", "header\nrow\t41\ta*b\t1\t1\t0\t1*0\n");
        File.WriteAllBytes(scratch.FilePath("a.txt"), Encoding.Latin1.GetBytes("x\t1\n\"a\t\"\"b\n\"\t1\t\xd6\xd0\nx\t7\nx\t8\ty\nx\t8\ty"));
        scratch.Write("b.txt", "x\t1\nx\t+07\tz\nx\t2\t");
        byte[]? Lookup(int key, int col) => KeyIndex.RegisteredField(scratch.Root, 41, key, col);
        Check.True(Lookup(1, 0)!.AsSpan().SequenceEqual("a\t\"b\n"u8));
        Check.True(Lookup(1, 2)!.SequenceEqual(new byte[] { 0xd6, 0xd0 }));
        Check.True(Lookup(2, 2) is { Length: 0 });
        Check.True(Lookup(2, 3) == null);
        foreach (int key in new[] { 7, 8, 99 }) Check.True(Lookup(key, 2) == null);
    }

    [Test]
    public static void signed_decimal_keys_must_occur_exactly_once()
    {
        var data = "-2147483648\n2147483647\n2147483648\n-2147483649\n+07\n7\n007\n-0\n0\n12x\n1.2\n  -12  "u8.ToArray();
        var index = KeyIndex.Parse(data, 0, 0);
        foreach (int key in new[] { int.MinValue, int.MaxValue, -12 }) Check.True(index.Unique(key));
        foreach (int key in new[] { 7, 0, 12, 1, 99 }) Check.True(!index.Unique(key));
    }

    [Test]
    public static void counts_blank_and_multiline_records_and_skips_missing_keys()
    {
        var data = Encoding.Latin1.GetBytes("\r\n\"a\r\nb\"\t4\r\n\"a\t\"\"b\"\t\" +04 \"\rshort\n\xd6\xd0\t-5");
        var index = KeyIndex.Parse(data, 1, 2);
        Check.True(index.Unique(4));
        Check.True(index.Unique(-5));
    }

    [Test]
    public static void bom_precedes_first_quoted_key()
    {
        foreach (var encoding in new[] { Encoding.UTF8, Encoding.Unicode, Encoding.BigEndianUnicode })
            Check.True(KeyIndex.Parse(encoding.GetBytes("\ufeff\"-8\"\t中"), 0, 0).Unique(-8));
    }

    [Test]
    public static void rejects_malformed_quotes_even_outside_key_column()
    {
        foreach (string text in new[] { "1\t\"open", "1\t\"x\"y" })
        {
            try { KeyIndex.Parse(Encoding.UTF8.GetBytes(text), 0, 0); }
            catch (InvalidDataException) { continue; }
            throw new Exception("Invalid quoted field was accepted");
        }
    }

    [Test]
    public static void scene71_guard_uses_registered_money_line()
    {
        Verify("",
            ("entry-check 0 25 1 1 481 1 999", "OK 1 1000"),
            ("scene-write 0 25 1 999", "OK 2 1000"),
            ("entry-check 0 25 1 1 481 1 999", "OK 3 1000"),
            ("world-step 1000 0 0 0 -", "OK catchup_capped 1000 11 11 11 11 1=flag_not_enabled 2 3=guards_passed"));
    }

    [Test]
    public static void only_unique_keys_in_column_zero_resolve_in_a_headerless_table()
    {
        Verify("101\t303\n202\t1\n404\t2\n202\t3\n",
            ("entry-check 0 1 1 1 101 7 0", "OK 1 40"),
            ("entry-check 0 1 1 1 202 7 0", "OK 2 40"),
            ("entry-check 0 1 1 1 303 7 0", "OK 3 40"),
            ("world-step 40 0 0 0 -", "OK advanced 40 1 1 1 1 1=guards_passed 2=definition_missing 3=definition_missing"),
            ("world-step 80 0 0 - -", "OK advanced 80 1 1 2 2"));
    }

    [Test]
    public static void leaving_and_reentering_does_not_rebind_pending_checks()
    {
        Verify("101\t1\n",
            ("entry-check 0 1 1 1 101 7 0", "OK 1 40"),
            ("entry-check 0 2 1 1 101 7 0", "OK 2 80"),
            ("leave 1 1", "OK"),
            ("world-step 40 0 0 0 -", "OK advanced 40 1 1 1 1 1=player_unavailable"),
            ("enter 1 10 1", "OK 2"),
            ("entry-check 40 1 1 2 101 7 0", "OK 3 80"),
            ("world-step 80 0 0 - -", "OK advanced 80 1 1 2 2 2=player_unavailable 3=guards_passed"));
    }

    [Test]
    public static void same_frame_checks_observe_scene_writes_in_timer_id_order()
    {
        Verify("101\t1\n",
            ("entry-check 0 1 1 1 101 99 7", "OK 1 40"),
            ("scene-write 0 1 99 7", "OK 2 40"),
            ("entry-check 0 1 1 1 101 99 7", "OK 3 40"),
            ("scene-write 0 1 99 8", "OK 4 40"),
            ("entry-check 0 1 1 1 101 99 7", "OK 5 40"),
            ("world-step 40 0 0 0 -", "OK advanced 40 1 1 1 1 1=flag_not_enabled 2 3=guards_passed 4 5=flag_not_enabled"),
            ("scene-word 99", "OK 8"));
    }

    [Test]
    public static void paused_checks_wait_for_simulation_and_dispatch_in_deadline_order()
    {
        Verify("101\t1\n",
            ("entry-check 0 2 1 1 101 7 9", "OK 1 80"),
            ("scene-write 0 1 7 9", "OK 2 40"),
            ("scene-timer 0 1", "OK 3 40"),
            ("world-step 80 0 1 0 -", "OK advanced 80 2 0 2 0"),
            ("scene-word 7", "OK 0"),
            ("world-step 120 0 0 - -", "OK advanced 120 1 1 3 1 2 3 1=guards_passed"),
            ("world-step 160 0 0 - -", "OK advanced 160 1 1 4 2"));
    }
}
