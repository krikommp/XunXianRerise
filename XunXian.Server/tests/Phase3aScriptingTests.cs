using System.Text;
using XunXian.Resources.Mount;
using XunXian.Resources.Text;
using XunXian.Resources.World;
using XunXian.Scripting.Compiler;
using XunXian.Scripting.Registration;

namespace Server;

static class Phase3aScriptingTests
{
    private static readonly Encoding Gb18030 = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;

    [Test]
    static void script_registration_parses_table_149_and_queries_bindings()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase3a-reg-");
        try
        {
            var mb = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "index_list.txt"),
                Gb18030.GetBytes("hdr\nscr\t149\tscripts\t0\t0\t0\t0*0*3*0*0\n"));
            File.WriteAllBytes(Path.Combine(mb.FullName, "scripts.txt"), Gb18030.GetBytes(
                "**id\tperm\tkey\tint OnEnter(int scene, int player)\tvoid OnTick(void* ctx)\n" +
                "0\t0\tiPlayerID位置\t2\t0\n" +
                "1\t0\tc_demo\t1\t0\n"));

            using var res = new WorldResources(dir.FullName, ["mb"]);
            var main = TableSet.Load(res, "mb");
            var scripts = new Dictionary<string, ScriptSource>(StringComparer.Ordinal)
            {
                ["scene/c_demo.c"] = new ScriptSource("int OnEnter(int s, int p) { return 1; }", "utf-8", [])
            };

            var reg = new ScriptRegistration(main.Manager.Table(149), scripts);
            Check.Equal(2, reg.Slots.Length);
            Check.Equal("OnEnter", reg.Slot(0).FunctionName);
            Check.Equal(2, reg.Slot(0).PlayerArgumentPosition);

            var bound0 = reg.QueryBinding("C_DEMO", 0)!;
            Check.Equal("awaiting_module_and_declaration_result", bound0.State);
            Check.Equal("scene/c_demo.c", bound0.SourcePaths[0]);

            var bound1 = reg.QueryBinding("c_demo", 1)!;
            Check.Equal("disabled", bound1.State);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void pixel_script_preprocessor_and_lexer_expand_macros_and_tokenize()
    {
        var files = new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["inc/defs.h"] = "#define MUL(a, b) ((a) * (b))\n#define FLAG 1\n",
            ["main.c"] = """
                #include "inc/defs.h"
                // comment ignored
                #if defined(FLAG) && (1 + 2 == 3)
                int x = MUL(3, 4); /* block
                comment */
                #else
                int x = 0;
                #endif
                """,
        };

        var prep = PixelScriptPreprocessor.Preprocess(p => files[p], "main.c");
        Check.Equal(2, prep.IncludedFiles.Length);

        var tokens = PixelScriptLexer.Tokenize(prep.Source);
        Check.Equal("int", tokens[0].Text);
        Check.Equal("x", tokens[1].Text);
        Check.Equal("=", tokens[2].Text);
        Check.True(tokens.Any(t => t.Kind == PixelTokenKind.Number && t.Text == "3"));
        Check.True(tokens.Any(t => t.Kind == PixelTokenKind.Number && t.Text == "4"));
        Check.True(!tokens.Any(t => t.Text == "0"));
    }

    private sealed class FakeCtx(int prep, int[] setters, int exec) : XunXian.Scripting.Startup.IStartupScriptContext
    {
        public int Prepare(int functionId) => prep;
        public int SetDword(int index, int value) => setters[index];
        public int Execute(int mode) => exec;
    }

    [Test]
    static void startup_script_dispatcher_matches_engine_return_cases()
    {
        Check.True(!XunXian.Scripting.Startup.StartupScriptDispatcher.DispatchCallback(null, new FakeCtx(0, [0, 0], 0), [1, 2]));
        Check.True(!XunXian.Scripting.Startup.StartupScriptDispatcher.DispatchCallback(-1, new FakeCtx(0, [0, 0], 0), [1, 2]));
        Check.True(XunXian.Scripting.Startup.StartupScriptDispatcher.DispatchCallback(10, new FakeCtx(1, [0, 0], 0), [1, 2]));
        Check.True(!XunXian.Scripting.Startup.StartupScriptDispatcher.DispatchCallback(10, new FakeCtx(0, [-1, 0], 0), [1, 2]));
        Check.True(XunXian.Scripting.Startup.StartupScriptDispatcher.DispatchCallback(10, new FakeCtx(0, [0, 0], 0), [1, 2]));
        Check.True(!XunXian.Scripting.Startup.StartupScriptDispatcher.DispatchCallback(10, new FakeCtx(0, [0, 0], 2), [1, 2]));
    }
}
