using System.Formats.Tar;
using System.IO.Compression;
using System.Security.Cryptography;
using System.Text.Json;

namespace Server;

static class DynamicArchiveTests
{
    [Test(RequiresEnvironment = "XX_DYNAMIC_ARCHIVE")]
    static void restored_events_initialize_and_reload()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var hashes = new Dictionary<string,string> {
                ["index_list.txt"]="474e98f62b03db43c173cd45dc85b9b30741bbbdddd4bd00a9337b49bfb91174",
                ["world_event.txt"]="15805710c4fb1f5c64d52cbdff737511862eb672b048d5efaa48afff925b873e"
            };
            using var file = File.OpenRead(Environment.GetEnvironmentVariable("XX_DYNAMIC_ARCHIVE")!);
            using var gzip = new GZipStream(file,CompressionMode.Decompress);
            using var tar = new TarReader(gzip);
            while (hashes.Count>0 && tar.GetNextEntry() is { } entry)
            {
                var name = Path.GetFileName(entry.Name);
                if (!entry.Name.EndsWith("/TTYGZS/dynamicmb/"+name,StringComparison.Ordinal) || !hashes.Remove(name,out var hash)) continue;
                using var output = File.Create(Path.Combine(dir.FullName,name));
                entry.DataStream!.CopyTo(output);
                output.Position=0;
                Check.Equal(hash,Convert.ToHexStringLower(SHA256.HashData(output)));
            }
            Check.Equal(0,hashes.Count);
            using var report = new StringWriter();
            Check.Equal(0,EventInspection.Run(dir.FullName,"2024-01-01T12:00:00",report,Environment.GetEnvironmentVariable("XX_MAIN_ROOT")));
            using var json = JsonDocument.Parse(report.ToString());
            var root=json.RootElement;
            Check.Equal(827,root.GetProperty("runtime").GetProperty("Events").GetArrayLength());
            Check.Equal(581,root.GetProperty("notices").GetProperty("Events").GetArrayLength());
            var summary=root.GetProperty("state").GetProperty("Summary");
            Check.Equal(646,summary.GetProperty("Enabled").GetInt32());
            Check.Equal(23,summary.GetProperty("EnabledAndScheduleMatch").GetInt32());
            var table=new WorldEventReload(dir.FullName);
            var original=table.Active;
            var path=Path.Combine(dir.FullName,"world_event.txt");
            File.SetLastWriteTimeUtc(path,File.GetLastWriteTimeUtc(path).AddSeconds(3));
            Check.Equal("replaced",table.Check(path).State);
            Check.True(ReferenceEquals(original,table.Previous));
            Check.Equal(827,table.Active.OrderedRows.Count);
        }
        finally { dir.Delete(true); }
    }
}
