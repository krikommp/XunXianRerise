using System.Diagnostics;

namespace Server;

static class SceneWorkerTests
{
    internal static string[] Run(string directory, string root, params string[] commands) => RunMap(directory,root,null,71,9,commands);

    internal static string[] RunMap(string directory,string root,string? map,int scene,int host,params string[] commands)
    {
        var start = new ProcessStartInfo(Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet")
        {
            UseShellExecute = false, RedirectStandardInput = true, RedirectStandardOutput = true,
            RedirectStandardError = true, StandardInputEncoding = new System.Text.UTF8Encoding(false),
            ArgumentList = { typeof(Program).Assembly.Location, "scene", directory, scene.ToString(), host.ToString(), "1", "4", root }
        };
        foreach (var key in new[]{"XX_EVENT_ROOT","XX_SCENE_ID","XX_RESOURCE_ROOT","XX_ENTRY_TABLE"}) start.Environment.Remove(key);
        if (map!=null) start.ArgumentList.Add(map);
        using var process = Process.Start(start)!;
        var output = process.StandardOutput.ReadToEndAsync();
        var errors = process.StandardError.ReadToEndAsync();
        foreach (var command in commands) process.StandardInput.WriteLine(command);
        process.StandardInput.Close();
        if (!process.WaitForExit(30000))
        {
            process.Kill();
            process.WaitForExit();
            throw new TimeoutException($"scene worker timed out after {commands.Length} commands: {errors.Result}");
        }
        Check.Equal(0,process.ExitCode,errors.Result);
        var lines = output.Result.Split(['\r','\n'],StringSplitOptions.RemoveEmptyEntries);
        Check.Equal(commands.Length+1,lines.Length,errors.Result);
        Check.Equal("READY scene",lines[0]);
        return lines;
    }

    internal static byte[] Snapshot(string line)
    {
        Check.True(line.StartsWith("OK ",StringComparison.Ordinal));
        return Convert.FromBase64String(line[3..]);
    }

    [Test] static void wrong_map_rejected_before_instance_creation()
    {
        var dir=Directory.CreateTempSubdirectory();
        try
        {
            var store=Path.Combine(dir.FullName,"store");
            File.WriteAllText(Path.Combine(dir.FullName,"index_list.txt"),"hdr\nscene\t123\tscenes\t1\t1\t0\t1*0\n");
            File.WriteAllText(Path.Combine(dir.FullName,"scenes.txt"),"hdr\nfb_menpai\t300\n");
            var start=new ProcessStartInfo(Environment.GetEnvironmentVariable("DOTNET_HOST_PATH") ?? "dotnet")
            {
                UseShellExecute=false,RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true,
                ArgumentList={typeof(Program).Assembly.Location,"scene",store,"300","1","1","4",dir.FullName,dir.CreateSubdirectory("fb_bangpai01").FullName}
            };
            using var process=Process.Start(start)!;
            process.StandardInput.Close();
            if (!process.WaitForExit(10000)) {process.Kill(); process.WaitForExit(); throw new TimeoutException();}
            Check.Equal(1,process.ExitCode);
            Check.Equal("scene_map_mismatch",process.StandardError.ReadToEnd().Trim());
            Check.Equal("",process.StandardOutput.ReadToEnd());
            Check.True(!Directory.Exists(store));
        }
        finally {dir.Delete(true);}
    }

    [Test] static void scene_reopens_and_retries_recovery_without_duplicate_packets()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var directory = dir.CreateSubdirectory("scene").FullName;
            var root = dir.CreateSubdirectory("resources").FullName;
            File.WriteAllText(Path.Combine(root,"index_list.txt"),"hdr\nlevel\t33\tlevel\t0\t1\t0\t3*3*3*3*3*3*3\n");
            File.WriteAllText(Path.Combine(root,"level.txt"),"hdr\n10\t0\t0\t2\t4\t5\t10\n");
            string? actualRoot = Environment.GetEnvironmentVariable("XX_SCENE_TEST_ROOT");
            root = actualRoot ?? root;
            var seed = SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]);
            seed = SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>
                {{1,10},{4,24},{5,20},{6,40},{7,1},{8,1},{10,1},{25,1},{26,100},{42,1}});
            Check.Equal("ERR navigation_disabled",Run(directory,root,"door missing get")[1]);
            const string enter = "enter 1 7", recover = "recover 1 1 1 12 9 0 5", snapshot = "snapshot 1 1";
            var first = Run(directory,root,"import "+Convert.ToBase64String(seed),enter,"move 1 1 0 11 4 5 6",recover,snapshot);
            Check.Equal("OK",first[1]);
            Check.Equal("OK 1 0",first[2]);
            Check.Equal("OK 1 4 5 6",first[3]);
            Check.Equal("OK 2 7",first[4]);
            var saved = Snapshot(first[5]);
            var expected = SavedPlayerState.UpdateAttributes(seed,new Dictionary<int,int>{{7,15},{8,15},{10,actualRoot == null ? 6 : 3},{25,51}});
            Check.True(saved.SequenceEqual(SavedLocation.RelocatePlayerSave(expected,71,9,[4,5,6])));

            var reopened = Run(directory,root,enter,snapshot,recover,"snapshot 1 2","recover 1 2 1 12 9 0 5","snapshot 1 2");
            Check.Equal("OK 2 2",reopened[1]);
            Check.Equal("ERR world:StaleSession",reopened[2]);
            Check.Equal("ERR world:StaleSession",reopened[3]);
            Check.True(saved.SequenceEqual(Snapshot(reopened[4])));
            Check.Equal("OK 2 0",reopened[5]);
            Check.True(saved.SequenceEqual(Snapshot(reopened[6])));
        }
        finally { dir.Delete(true); }
    }
}
