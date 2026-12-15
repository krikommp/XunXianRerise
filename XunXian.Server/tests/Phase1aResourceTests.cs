using System.Formats.Tar;
using System.IO.Compression;
using System.Text;
using XunXian.Core.Text;
using XunXian.Resources.Mount;
using XunXian.Resources.Tables;
using XunXian.Resources.Text;

namespace Server;

static class Phase1aResourceTests
{
    [Test]
    static void source_lexer_masks_comments_and_preserves_strings_and_lines()
    {
        var input = "int a = 1; // line // comment\nchar* s = \"keep // and /* */\"; /* block\nspan */ int b = 2;";
        var masked = SourceLexer.MaskComments(input);

        Check.Equal(input.Length, masked.Length);
        Check.Equal(input.Split('\n').Length, masked.Split('\n').Length);
        Check.True(masked.Contains("int a = 1;"));
        Check.True(masked.Contains("\"keep // and /* */\""));
        Check.True(masked.Contains("int b = 2;"));
        Check.True(!masked.Contains("comment"));
        Check.True(!masked.Contains("block"));
        Check.True(!masked.Contains("span"));
    }

    [Test]
    static void table_reader_parses_typed_values_and_multiline_quoted_tsv()
    {
        Check.Equal("a/b/c.txt", TableReader.ResourcePath(@"a\b\c.txt"));
        bool badPath = false;
        try { TableReader.ResourcePath("../escape.txt"); } catch (ArgumentException) { badPath = true; }
        Check.True(badPath);

        Check.Equal(-42, TableReader.ParseInt(" -42 "));
        Check.Equal(1.5f, TableReader.ParseFloat("1.5"));

        var arr = (object?[])TableReader.TypedValue("10**20", 4)!;
        Check.Equal(3, arr.Length);
        Check.Equal(10, (int)arr[0]!);
        Check.Equal("", (string)arr[1]!);
        Check.Equal(20, (int)arr[2]!);

        var tsv = Encoding.UTF8.GetBytes("id\ttext\n1\t\"line1\nline2\"\n2\t\"a\"\"b\"\n");
        var parsed = TableReader.ReadTsvRows(tsv, "utf-8");
        Check.Equal(3, parsed.Count);
        Check.Equal(1, parsed[0].EndLine);
        Check.Equal(3, parsed[1].EndLine);
        Check.Equal("line1\nline2", parsed[1].Fields[1]);
        Check.Equal(4, parsed[2].EndLine);
        Check.Equal("a\"b", parsed[2].Fields[1]);
    }

    [Test]
    static void table_loader_validates_catalog_ambiguous_keys_and_follow_array()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase1a-tables-");
        try
        {
            var gbk = CodePagesEncodingProvider.Instance.GetEncoding(54936)!;
            File.WriteAllBytes(Path.Combine(dir.FullName, "index_list.txt"),
                gbk.GetBytes("hdr\nitem\t41\titems_a*items_b\t0\t1\t0\t0*3*4s\nref\t99\trefs\t0\t1\t0\t0*4\n"));
            File.WriteAllBytes(Path.Combine(dir.FullName, "items_a.txt"),
                gbk.GetBytes("h\n10\t剑\t100*200\n20\t盾\t300\n"));
            File.WriteAllBytes(Path.Combine(dir.FullName, "items_b.txt"),
                gbk.GetBytes("h\n20\t重复盾\t400\n"));
            File.WriteAllBytes(Path.Combine(dir.FullName, "refs.txt"),
                gbk.GetBytes("h\n1\t10*20\n2\t0\n"));

            var mount = new TableMount(dir.FullName);
            var mgr = TableManager.Load(mount.Read, [41, 99]);

            Check.Equal("剑", mgr.Raw(41, 10, 1));
            var (refKey, target) = mgr.FollowArray(99, 1, 1, 0, 41);
            Check.Equal(10, refKey);
            Check.Equal("剑", target.Cells[1]);

            bool ambiguous = false;
            try { mgr.Table(41).Row(20); } catch (AmbiguousRowException) { ambiguous = true; }
            Check.True(ambiguous);

            bool missing = false;
            try { mgr.Table(41).Row(999); } catch (MissingRowException) { missing = true; }
            Check.True(missing);

            bool badRef = false;
            try { mgr.FollowArray(99, 2, 1, 0, 41); } catch (TableReferenceException ex) when (ex.Code == "invalid_reference") { badRef = true; }
            Check.True(badRef);
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }

    [Test]
    static void text_resources_decodes_scripts_and_refresh_tables()
    {
        var gbk = CodePagesEncodingProvider.Instance.GetEncoding(936)!;
        var badword = TextResources.DecodeBadword(gbk.GetBytes("// comment\n\"敏感词\"\n\"敏感词\"\n"));
        Check.Equal(2, badword.DataLines);
        Check.Equal(1, badword.DistinctWords);

        var scriptBytes = Encoding.UTF8.GetBytes(
            "// #include \"ignored.h\"\n#include \"sub\\\\a.h\";\n#include <../../escape.h>\n#include \\\n\"b.h\"\n");
        var script = TextResources.LoadScript("npc/main.c", scriptBytes, "utf-8");
        Check.Equal(3, script.Includes.Length);
        Check.Equal("npc/sub/a.h", script.Includes[0].Candidate);
        Check.Equal(null, script.Includes[1].Candidate);
        Check.Equal(4, script.Includes[2].Line);
        Check.Equal("npc/b.h", script.Includes[2].Candidate);

        var refreshRaw = Encoding.UTF8.GetBytes(
            "刷新ID\t别名\t角色ID\tc3\tc4\tc5\t数量\t基准入口点\n" +
            "100\ta\t1\t0\t0\t0\t2\tp1\n" +
            "100\tb\t2\t0\t0\t0\t1\tp2\n" +
            "bad\tc\t3\t0\t0\t0\t1\tp3\n");
        var summary = TextResources.ParseTextResource("mb", "server/area_refresh/test.txt", refreshRaw);
        Check.Equal("npc-refresh", summary.Kind);
        Check.Equal("partial", summary.Status);
        Check.Equal(1, summary.DistinctIds);
        Check.Equal(1, summary.DuplicateIds);
        Check.Equal(4, summary.UnkeyedLines![0]);
    }

    [Test]
    static void world_resources_supports_directory_and_tar_gz_mounts()
    {
        var dir = Directory.CreateTempSubdirectory("xx-phase1a-mount-");
        try
        {
            var mbDir = Directory.CreateDirectory(Path.Combine(dir.FullName, "mb"));
            File.WriteAllBytes(Path.Combine(mbDir.FullName, "hello.txt"), "world"u8.ToArray());

            using (var mount = new WorldResources(dir.FullName, ["mb"]))
            {
                var names = mount.Names("mb");
                Check.Equal(1, names.Count);
                Check.Equal("hello.txt", names[0]);
                var blob = mount.Read("mb", "hello.txt");
                Check.Equal("disk", blob.Source);
                Check.Equal("world", Encoding.UTF8.GetString(blob.Data));
            }

            var tarGzPath = Path.Combine(dir.FullName, "world.tar.gz");
            using (var fs = File.Create(tarGzPath))
            using (var gz = new GZipStream(fs, CompressionLevel.Fastest))
            using (var tar = new TarWriter(gz))
            {
                var payload = Encoding.UTF8.GetBytes("archived-content");
                var entry = new PaxTarEntry(TarEntryType.RegularFile,
                    WorldResources.DefaultArchivePrefix + "mb/index_list.txt")
                {
                    DataStream = new MemoryStream(payload, writable: false)
                };
                tar.WriteEntry(entry);
            }

            using (var tarMount = new WorldResources(tarGzPath, ["mb"]))
            {
                var names = tarMount.Names("mb");
                Check.Equal(1, names.Count);
                Check.Equal("index_list.txt", names[0]);
                var blob = tarMount.Read("mb", "index_list.txt");
                Check.Equal("archived-content", Encoding.UTF8.GetString(blob.Data));
            }
        }
        finally
        {
            dir.Delete(recursive: true);
        }
    }
}
