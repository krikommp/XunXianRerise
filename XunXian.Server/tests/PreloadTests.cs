using System.Text.Json;

namespace Server;

static class PreloadTests
{
    sealed class Sample : IDisposable
    {
        readonly string root = Directory.CreateTempSubdirectory().FullName;
        public void Write(string file, string text) => File.WriteAllText(Path.Combine(root, file), text);
        public void Dispose() => Directory.Delete(root, true);
        public PreloadReport Inspect(string? tables = null) => Preload71.Inspect(tables ?? root, root);
        public void Scene(string required, string type = "33") =>
            Write("scene.txt", $"map\t71\t0\t{type}{new string('\t', 28)}washi{new string('\t', 6)}{required}");

        public Sample()
        {
            Directory.CreateDirectory(Path.Combine(root, "TTYGZS/debugS"));
            Write("index_list.txt", "header\nscene\t123\tscene\t1\t0\t0\t1\nscript\t149\tscript\t0\t0\t0\t1\nfee\t23\tfee\t0\t0\t0\t3");
            Scene("9");
            Write("script.txt", $"79\t0\tc_washi{new string('\t', 26)}1\t1");
            Write("fee.txt", "481\t50");
            Write("TTYGZS/debugS/gzs_cfg1.txt", "#define INDEX 1\n#include ../../common.txt");
            Write("TTYGZS/debugS/gzs_cfg9.txt", "#define INDEX 9\n#define TRADE\n#include ../../common.txt");
            Write("common.txt", "GZS {\nnSvrIdx = $(INDEX)\n}\n#ifdef TRADE\nServerSet {\niSvrType = $(INDEX)\nother = private_value\n}\n#endif");
        }
    }

    [Test]
    static void HostInputsRemainIndependentOfMainTables()
    {
        using var sample = new Sample();
        var path = Environment.GetEnvironmentVariable("XX_SCENE_TEST_ROOT");
        var archive = File.Exists(path) ? path : null;
        var report = sample.Inspect(archive);
        Check.Equal(33,report.SceneType);
        Check.Equal(9,report.RequiredHostType);
        Check.Equal(50,report.Fee);
        Check.Equal(0,report.DependencyGaps.Length);
        Check.Equal("skipped_host_type",report.Configurations[0].Route);
        Check.Equal("eligible_for_construction",report.Configurations[1].Route);
        sample.Write("TTYGZS/debugS/gzs_cfg9.txt","#include absent.txt");
        var missing = sample.Inspect(archive);
        Check.Equal("skipped_host_type",missing.Configurations[0].Route);
        Check.Equal("unknown",missing.Configurations[1].Route);
        Check.Equal("unknown",missing.InstanceCreated);
    }

    [Test]
    static void DualConfigReportsStaticGateAndEvidence()
    {
        using var sample = new Sample();
        var report = sample.Inspect();
        Check.Equal(0, report.DependencyGaps.Length);
        Check.Equal(50, report.Fee);
        var world = report.Configurations[0];
        var trade = report.Configurations[1];
        Check.Equal("default_zero", world.Host.Source);
        Check.Equal(1, world.Host.ServerIndex);
        Check.Equal("skipped_host_type", world.Route);
        Check.Equal(9, trade.Host.Value);
        Check.Equal(6, trade.Host.Settings.Last().Line);
        Check.Equal("eligible_for_construction", trade.Route);
        Check.Equal("39", report.Fields.Single(f => f.Column == 37).Evidence.Matches.Single().RawHex);
        Check.Equal("unknown", report.InstanceCreated);
        Check.True(!JsonSerializer.Serialize(report).Contains("private_value"));
    }

    [Test]
    static void MissingEvidenceNeverDefaultsToAHostMatch()
    {
        using var sample = new Sample();
        sample.Scene("");
        Check.True(sample.Inspect().Configurations.All(c => c.Route == "unknown"));
        sample.Scene("9", "2");
        Check.True(sample.Inspect().Configurations.All(c => c.Route == "not_preload_candidate"));
        sample.Scene("9");
        sample.Write("TTYGZS/debugS/gzs_cfg1.txt", "#include missing.txt");
        sample.Write("TTYGZS/debugS/gzs_cfg9.txt", "#define INDEX 8\n#define TRADE\n#include ../../common.txt\n");
        sample.Write("common.txt", "GZS {\nnSvrIdx = $(INDEX)\n}\nServerSet {\niSvrType = 9\n}");
        var report = sample.Inspect();
        Check.Equal("missing_file", report.Configurations[0].Reason);
        Check.Equal("server_index_mismatch", report.Configurations[1].Reason);
        Check.True(report.Configurations.All(c => c.Route == "unknown"));
    }

    [Test]
    static void DependencyGapsRemainSeparateFromHostDecision()
    {
        using var sample = new Sample();
        sample.Write("fee.txt", "481\t50\n481\t60");
        sample.Write("script.txt", "79\t0\twrong");
        var report = sample.Inspect();
        Check.Equal(null, report.Fee);
        Check.Equal("duplicate_key", report.Fields.Single(f => f.Key == 481).Status);
        Check.True(report.DependencyGaps.Contains("scriptRegistration"));
        Check.Equal("eligible_for_construction", report.Configurations[1].Route);
    }
}
