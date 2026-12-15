using System.Text;
using XunXian.Resources.Mount;
using XunXian.Resources.World;
using XunXian.Runtime.ControlPlane;
using XunXian.Runtime.Scenes;
using XunXian.Scripting.Compiler;

namespace Server;

static class M5ResidentServiceTests
{
    static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void resident_multi_scene_transfer_script_timers_and_control_plane_routing()
    {
        var dir = Directory.CreateTempSubdirectory("xx-m5-res-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            var dyn = Directory.CreateDirectory(Path.Combine(dir.FullName, "dynamicmb"));
            var script = Directory.CreateDirectory(Path.Combine(dir.FullName, "script"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));
            File.WriteAllBytes(Path.Combine(dyn.FullName, "index_list.txt"), Gb18030.GetBytes("h\n"));

            using var res = new WorldResources(dir.FullName, ["mb", "dynamicmb", "script"]);
            var world = WorldResourceSnapshot.Load(res);
            using var service = new ResidentSceneService(world);

            var saveRoot = Path.Combine(dir.FullName, "saves");
            var s1 = service.GetOrCreateSavedScene(saveRoot, new SceneTemplate(1, 1, 50), 1);
            var s2 = service.GetOrCreateSavedScene(saveRoot, new SceneTemplate(2, 1, 50), 1);

            var seed = SaveWriter.EncodePlayerSave(onlyId: 5001, accountId: 90, sceneId: 1, gzsIndex: 1, positionXyz: [1f, 0f, 1f]);
            s1.Import(seed);
            var m1 = s1.Enter(5001, 90);
            var m2 = service.TransferPlayer(m1, s1, s2, 90, (25f, 0f, 30f));
            var snap2 = SaveDocument.Parse(s2.Snapshot(m2));
            Check.Equal((ushort)2, (ushort)snap2.Scalar(28)!);
            Check.Equal(25f, (float)snap2.Scalar(1)!);

            var runtime = new GameplayRuntime(service);
            var prog = PixelScriptParser.Parse("int OnPulse(int scn_id, int tid) { G_GetScn(scn_id)->SetDwordTemp(1, tid); return 1; }");
            runtime.RegisterScript("OnPulse", prog);
            service.RegisterTimer(2, new ResidentTimerEntry(77, 1, "OnPulse", 5.0, 10.0, false));
            runtime.QueueNotice(88, "活动开启", 10.0);

            var tick = runtime.Tick(10.0);
            Check.Equal(1, tick.FiredTimers);
            Check.Equal(77L, runtime.ScriptHost.Scenes[2].TempState[1]);
            Check.Equal(1, runtime.DrainNotices().Count);

            var plane = new OfflineControlPlane();
            plane.RegisterLineRoute(3, [71, 72]);
            Check.Equal(3, plane.ResolveGzsForScene(71));
            Check.Equal(1, plane.ResolveGzsForScene(999, fallbackGzs: 1));
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
