using System.Text;
using XunXian.Resources.Mount;
using XunXian.Resources.World;

namespace Server;

static class Phase1bWorldResourceTests
{
    [Test]
    static void world_snapshot_builds_scene_areas_weather_and_merchants()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase1b-world-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            var dyn = Directory.CreateDirectory(Path.Combine(dir.FullName, "dynamicmb"));
            var script = Directory.CreateDirectory(Path.Combine(dir.FullName, "script"));
            Directory.CreateDirectory(Path.Combine(mb.FullName, "server", "area_refresh"));

            var enc = System.Text.CodePagesEncodingProvider.Instance.GetEncoding(54936)!;
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), enc.GetBytes(
                "hdr\n" +
                "item\t41\titems\t0\t1\t0\t0*3*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0*0\n" +
                "product\t50\tproducts\t0\t1\t0\t0*0\n" +
                "merchant\t95\tmerchants\t0\t1\t0\t0*0*4\n" +
                "area\t121\tareas\t1\t1\t0\t3*0*3*0*0*0*0*0*0*0*0*0*0*0*0*0*4\n" +
                "admin\t122\tadmins\t0\t1\t0\t0*3*3*0*0*0*0*0*0*4\n" +
                "scene\t123\tscenes\t1\t1\t0\t3*0*4*0\n"));

            File.WriteAllBytes(Path.Combine(mb.FullName, "items.txt"), enc.GetBytes(
                "h\n" +
                "1001" + new string('\t', 37) + "0\n" +
                "1002" + new string('\t', 37) + "1\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "products.txt"), enc.GetBytes("h\n501\t1001\n502\t1002\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "merchants.txt"), enc.GetBytes("h\n9\t1\t501*502\n10\t3\t501\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "areas.txt"), enc.GetBytes(
                "h\na\t3000\t门派区\t0\t0\t0\t0\t0\t0\t0\t0\t77\t0\t0\t0\t0\t300\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "admins.txt"), enc.GetBytes(
                "h\n77\t0\t晴区\t0\t0\t0\t0\t0\t0\t1*60\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "scenes.txt"), enc.GetBytes(
                "h\nfb_menpai\t300\t2999\t33\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "server", "area_refresh", "r1.txt"), enc.GetBytes(
                "刷新ID\t别名\t角色ID\tc3\tc4\tc5\t数量\t基准入口点\n1\tnpc\t10\t0\t0\t0\t1\tp0\n"));

            File.WriteAllBytes(Path.Combine(dyn.FullName, "index_list.txt"), enc.GetBytes("hdr\n"));
            File.WriteAllBytes(Path.Combine(script.FullName, "main.c"), enc.GetBytes("#include \"missing.h\"\n"));

            using var resources = new WorldResources(dir.FullName, ["mb", "dynamicmb", "script"]);
            var snapshot = WorldResourceSnapshot.Load(resources);

            Check.True(snapshot.SceneAreas != null);
            Check.Equal("loaded", snapshot.SceneAreas!.Status);
            var s300 = snapshot.SceneAreas.Scenes[300];
            Check.True(s300.Derived);
            Check.Equal(3000, s300.EffectiveIds[0]);

            var weather = snapshot.AreaWeather.Query(300);
            Check.Equal("found", weather.Status);
            Check.Equal(1, weather.Entries.Length);
            Check.Equal("weather_array_present", weather.Entries[0].WeatherInputGate);

            var merchant9 = snapshot.Merchants.Query(9)!;
            Check.Equal("registered", merchant9.Status);
            Check.Equal(1, merchant9.Candidates().Length);
            Check.Equal(501, merchant9.Candidates()[0].ProductId);
            Check.Equal("deferred_type_3", snapshot.Merchants.Query(10)!.Status);

            Check.Equal(1, snapshot.Refresh.Count);
            Check.Equal(1, snapshot.UnresolvedIncludes.Count);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void startup_config_and_configured_world_resolve_directory_payload()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase1b-cfg-");
        try
        {
            var debugS = Directory.CreateDirectory(Path.Combine(dir.FullName, "runtime", "xx", "shm", "TTYGZS", "debugS"));
            var mbDir = Directory.CreateDirectory(Path.Combine(dir.FullName, "runtime", "xx", "shm", "TTYGZS", "mb"));
            File.WriteAllBytes(Path.Combine(mbDir.FullName, "index_list.txt"), "hdr\n"u8.ToArray());

            File.WriteAllBytes(Path.Combine(debugS.FullName, "gzs_cfg1.txt"), Encoding.UTF8.GetBytes(
                "#define RES_DIR /opt/xxserver/runtime/xx/shm/TTYGZS\n" +
                "#define LINE_IDX 1\n" +
                "#ifdef RES_DIR\n" +
                "ServerSet\n{\n  szResPath = $(RES_DIR)\n  szCharSet = GB18030\n  iSvrType = 1\n}\n" +
                "GZS\n{\n  nSvrIdx = $(LINE_IDX)\n}\n" +
                "#endif\n"));

            var (mount, summary) = ConfiguredWorld.Open(dir.FullName, ["mb"], "world");
            using (mount)
            {
                Check.Equal("runtime/xx/shm/TTYGZS", summary.WorldRootInPayload);
                Check.Equal("ServerSet.szResPath", summary.RootSource);
                Check.Equal("GB18030", summary.CharacterEncoding);
                Check.Equal("1", summary.ServerIndexSettings[0].Value);
                Check.Equal(1, mount.Names("mb").Count);
            }
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
