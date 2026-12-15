using System.Text;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.World;
using XunXian.Scripting.Compiler;
using XunXian.Scripting.Vm;

namespace Server;

static class Phase3bPixelScriptVmTests
{
    private static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void pixel_script_vm_executes_control_flow_enums_arrays_recursion_and_strings()
    {
        const string source = """
            enum Mode { MODE_A = 1, MODE_B };
            int g_arr[3] = { 10, 20, 30 };

            int fib(int n) {
                if (n <= 1) return n;
                return fib(n - 1) + fib(n - 2);
            }

            int run_all(int mode) {
                int sum = 0;
                for (int i = 0; i < 3; i++) {
                    if (i == 1) continue;
                    sum += g_arr[i];
                }
                switch (mode) {
                    case MODE_A:
                        sum += 5;
                    case MODE_B:
                        sum += 7;
                        break;
                    default:
                        sum += 100;
                        break;
                }
                string msg = "v=";
                msg += fib(6);
                if (G_Strcmp(msg.c_str(), "v=8") == 0) {
                    sum += 1;
                }
                return sum;
            }
            """;

        var program = PixelScriptParser.Parse(source);
        // 10 + 30 = 40; MODE_A falls through MODE_B (+5+7=52); fib(6)=8 (+1=53)
        var resA = PixelScriptVm.Execute(program, "run_all", [1L]);
        Check.Equal(53L, Convert.ToInt64(resA));

        // 40 + 100 + 1 = 141
        var resDefault = PixelScriptVm.Execute(program, "run_all", [99L]);
        Check.Equal(141L, Convert.ToInt64(resDefault));
    }

    [Test]
    static void world_script_host_reads_excel_tables_updates_temps_and_tracks_unbound_calls()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase3b-host-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"),
                Gb18030.GetBytes("hdr\ncfg\t900\tcfg\t0\t1\t0\t0*3*4\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "cfg.txt"),
                Gb18030.GetBytes("h\n42\t奖励\t11*22*33\n"));

            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");

            var host = new WorldScriptHost(tables: main.Manager, currentScriptKey: "test_mod");
            host.EnsureScene(300);
            host.EnsurePlayer(7001);

            const string code = """
                int on_enter(int scn_id, int player_gid) {
                    SExcelLine* row = G_GetExcelLine(900, 42);
                    int v = row->SafeGetArrayInt(2, 1);
                    CScnUnitS* scn = G_GetScn(scn_id);
                    scn->SetDwordTemp(5, v);
                    CServerCha* p = G_GetPlayer(player_gid);
                    p->GetPlayerDataMng()->SetDwordTemp(48, 1);
                    int unknown = SomeUnboundNative(123);
                    return v + unknown;
                }
                """;

            var prog = PixelScriptParser.Parse(code);
            var ret = PixelScriptVm.Execute(prog, "on_enter", [300L, 7001L], host);
            Check.Equal(22L, Convert.ToInt64(ret));
            Check.Equal(22L, host.Scenes[300].TempState[5]);
            Check.Equal(1L, host.Players[7001].DwordTemp[48]);
            Check.Equal(1, host.UnboundCalls.Count);
            Check.Equal("SomeUnboundNative", host.UnboundCalls[0].Name);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
