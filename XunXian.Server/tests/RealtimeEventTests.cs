using System.Diagnostics;
using System.Text.Json;

namespace Server;

static class RealtimeEventTests
{
    static (int Exit, string[] Lines, string Error) Run(string journal, string? root, string? sceneRoot = null)
    {
        var start = new ProcessStartInfo(Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet")
        {
            UseShellExecute = false, RedirectStandardInput = true, RedirectStandardOutput = true,
            RedirectStandardError = true, StandardInputEncoding = new System.Text.UTF8Encoding(false),
            ArgumentList = { typeof(Program).Assembly.Location, "worker", journal, "8", "--realtime" }
        };
        foreach (var key in new[]{"XX_EVENT_ROOT","XX_SCENE_ID","XX_RESOURCE_ROOT","XX_ENTRY_TABLE"}) start.Environment.Remove(key);
        if (root != null) start.Environment["XX_EVENT_ROOT"] = root;
        if (sceneRoot != null)
        {
            start.Environment["XX_SCENE_ID"] = "71";
            start.Environment["XX_RESOURCE_ROOT"] = sceneRoot;
        }
        using var process = Process.Start(start)!;
        var output = process.StandardOutput.ReadToEndAsync();
        var errors = process.StandardError.ReadToEndAsync();
        process.StandardInput.Write("event-status\nevent-status\r\n");
        process.StandardInput.Close();
        if (!process.WaitForExit(10000)) { process.Kill(); throw new TimeoutException(); }
        return (process.ExitCode,output.Result.Split(['\r','\n'],StringSplitOptions.RemoveEmptyEntries),errors.Result);
    }

    [Test] static void scene71_checks_bindings_before_opening_journal()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var log = Path.Combine(dir.FullName,"scene.log");
            File.WriteAllText(Path.Combine(dir.FullName,"index_list.txt"),"hdr\nscene\t123\tscene\t0\t1\t0\t0\n");
            File.WriteAllText(Path.Combine(dir.FullName,"scene.txt"),"hdr\n71\twrong\n");
            var rejected = Run(log,null,dir.FullName);
            Check.Equal(1,rejected.Exit);
            Check.True(rejected.Error.Contains("table 123, key 71, column 31") && !File.Exists(log));
            if (Environment.GetEnvironmentVariable("XX_SCENE_TEST_ROOT") is string archive && File.Exists(archive))
            {
                var accepted = Run(log,null,archive);
                Check.Equal(0,accepted.Exit,accepted.Error);
                Check.True(accepted.Lines.SequenceEqual(["READY 2","OK disabled","OK disabled"]));
            }
        }
        finally { dir.Delete(true); }
    }

    [Test] static void watch_is_opt_in_and_status_is_read_only()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            string FileAt(string name) => Path.Combine(dir.FullName,name);
            var disabled = Run(FileAt("off.log"),null);
            Check.Equal(0,disabled.Exit,disabled.Error);
            Check.True(disabled.Lines.SequenceEqual(["READY 2","OK disabled","OK disabled"]));
            File.WriteAllText(FileAt("index_list.txt"),"hdr\nevent\t3\tworld_event\t1\t1\t0\t1*0*0*0*0*4*4*4*4*0\n");
            File.WriteAllText(FileAt("world_event.txt"),"hdr\nevent\t5\t1\t5\t3\t\t\t11*0\t23*0\t\n");
            var enabled = Run(FileAt("on.log"),dir.FullName);
            Check.Equal(0,enabled.Exit,enabled.Error);
            Check.Equal(3,enabled.Lines.Length);
            Check.Equal("READY 2",enabled.Lines[0]);
            Check.Equal(enabled.Lines[1],enabled.Lines[2]);
            using var json = JsonDocument.Parse(enabled.Lines[1][3..]);
            Check.Equal(1,json.RootElement.GetProperty("Checks").GetInt32());
            Check.Equal(1500,json.RootElement.GetProperty("NextCheckStep").GetInt32());
            Check.Equal(1,json.RootElement.GetProperty("Records").GetInt32());
            Check.Equal("unchanged",json.RootElement.GetProperty("State").GetString());
        }
        finally { dir.Delete(true); }
    }

    [Test] static void watch_invalid_registration_fails_before_journal_creation()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            File.WriteAllText(Path.Combine(dir.FullName,"index_list.txt"),"hdr\nequip\t3\tequipment\t1\t1\t0\t1*0*5\n");
            var journal = Path.Combine(dir.FullName,"bad.log");
            var result = Run(journal,dir.FullName);
            Check.Equal(1,result.Exit);
            Check.True(result.Error.Contains("world_event.txt") && result.Lines.Length==0);
            Check.True(!File.Exists(journal));
        }
        finally { dir.Delete(true); }
    }
}
