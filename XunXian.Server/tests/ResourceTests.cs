using System.Text;
using System.Text.Json;

namespace Server;

static class ResourceTests
{
    private sealed class Sample : IDisposable
    {
        public string Root { get; } = Directory.CreateTempSubdirectory().FullName;
        public void Write(string file, string text) => File.WriteAllText(Path.Combine(Root, file), text);
        public void Dispose() => Directory.Delete(Root, true);
    }

    [Test]
    static void LookupRetainsAllSourcesAndExactBytes()
    {
        using var sample = new Sample();
        sample.Write("index_list.txt", "header\ndef\t23\t/a*b\t0\t1\t0\t3\nscene\t123\tscene\t1\t0\t0\t1\nscript\t149\tscript\t0\t0\t1\t0*3\n");
        sample.Write("a.txt", "header\n481\t50\n2\n3\t\n4\told");
        sample.Write("b.txt", "header\n+04\tnew");
        File.WriteAllBytes(Path.Combine(sample.Root, "scene.txt"), Encoding.Latin1.GetBytes("\xd6\xd0\t71"));
        const string token = "\"a\t\"\"b\r\n\"";
        File.WriteAllText(Path.Combine(sample.Root, "script.txt"), "71\t" + token, Encoding.BigEndianUnicode);
        var catalog = ResourceCatalog.Read(sample.Root);
        Check.Equal(3, catalog.Rows.Count);
        Check.Equal("b.txt", catalog.Rows[0].Members[1]);
        Check.Equal(new FieldSource("a.txt", 2, 1, "3530", "3530"), catalog.Lookup(23, 481, 1).Matches.Single());
        Check.Equal("missing_column", catalog.Lookup(23, 2, 1).Status);
        Check.Equal("empty", catalog.Lookup(23, 3, 1).Status);
        Check.Equal("missing_key", catalog.Lookup(23, 5, 1).Status);
        Check.Equal("not_registered", catalog.Lookup(999, 5, 1).Status);
        var duplicate = catalog.Lookup(23, 4, 1);
        Check.Equal("duplicate_key", duplicate.Status);
        Check.Equal(2, duplicate.Matches.Count);
        Check.Equal("b.txt", duplicate.Matches[1].File);
        Check.Equal("D6D0", catalog.Lookup(123, 71, 0).Matches.Single().RawHex);
        var script = catalog.Lookup(149, 71, 1).Matches.Single();
        Check.Equal(Convert.ToHexString(Encoding.BigEndianUnicode.GetBytes(token)), script.RawHex);
        Check.Equal(Convert.ToHexString(KeyIndex.RegisteredField(sample.Root, 149, 71, 1)!), script.ValueHex);
    }

    [Test]
    static void InspectionReportsIncompleteScansAndIsolatesBadRegistrations()
    {
        using var sample = new Sample();
        JsonElement Run(int exit, params string[] args)
        {
            using var output = new StringWriter();
            Check.Equal(exit, ResourceInspection.Run(args, output));
            return JsonSerializer.Deserialize<JsonElement>(output.ToString());
        }
        Check.Equal("missing_file", Run(2, "catalog", sample.Root).GetProperty("status").GetString());
        sample.Write("index_list.txt", "header\ndef\t23\ta*b\t0\t0\t0\t3\nscene\t123\t../outside\t1\t0\t0\t1\nscript\t149\tscript\t0\t0\t9\t1\n");
        sample.Write("a.txt", "481\t50");
        var rows = Run(0, "catalog", sample.Root).GetProperty("rows");
        Check.Equal("missing_file", rows[0].GetProperty("members")[1].GetProperty("status").GetString());
        Check.Equal("unsupported_format", rows[2].GetProperty("status").GetString());
        var catalog = ResourceCatalog.Read(sample.Root);
        Check.Equal("unsupported_format", catalog.Lookup(123, 71, 0).Status);
        Check.Equal("unsupported_format", catalog.Lookup(149, 71, 0).Status);
        Check.Equal("missing_file", Run(2, "field", sample.Root, "23", "481", "1").GetProperty("status").GetString());
        sample.Write("b.txt", "\"unfinished");
        Check.Equal("unsupported_format", catalog.Lookup(23, 481, 1).Status);
        sample.Write("b.txt", "9\t1");
        var match = Run(0, "field", sample.Root, "23", "481", "1").GetProperty("matches")[0];
        Check.Equal("3530", match.GetProperty("rawHex").GetString());
    }
}
