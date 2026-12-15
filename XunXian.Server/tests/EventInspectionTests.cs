using System.Text.Json;
namespace Server;

static class EventInspectionTests
{
    [Test] static void optional_main_tables_preserve_valid_text_and_report_bad_keys()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            string FileAt(string name) => Path.Combine(dir.FullName,name+".txt");
            File.WriteAllText(FileAt("index_list"),"hdr\nevent\t3\tevents\t1\t1\t0\t1*0*0*0*0*4*4*4*4*0*4*4*4*4\ntext\t28\ttext\t0\t0\t0\t0*1*0\n");
            File.WriteAllText(FileAt("events"),"hdr\nE\t7\t1\t3\t3\t\t\t11*0\t23*0\t5\t10028\t\t\t0\n");
            File.WriteAllText(FileAt("text"),"bad\tinvalid\r\n10028\t\"first\r\nsecond\"\t100\n");
            using var output = new StringWriter();
            Check.Equal(0,EventInspection.Run(dir.FullName,"2024-01-01T12:00:00",output,dir.FullName));
            using var json = JsonDocument.Parse(output.ToString());
            var root = json.RootElement;
            Check.Equal("loaded",root.GetProperty("mainTables").GetProperty("28").GetString());
            Check.Equal("missing_file",root.GetProperty("mainTables").GetProperty("415").GetString());
            var skipped = root.GetProperty("skippedKeys").GetProperty("28");
            Check.Equal(1,skipped.GetProperty("Count").GetInt32());
            Check.Equal(1,skipped.GetProperty("FirstRecord").GetInt32());
            var text = root.GetProperty("notices").GetProperty("ClientText").GetProperty("Entries").GetProperty("10028");
            Check.Equal(3,text.GetProperty("Line").GetInt32());
            Check.Equal("first\r\nsecond",text.GetProperty("TextRaw").GetString());

            var archive = Environment.GetEnvironmentVariable("XX_MAIN_ROOT");
            if (!File.Exists(archive)) return;
            using var archived = new StringWriter();
            Check.Equal(0,EventInspection.Run(dir.FullName,"2024-01-01T12:00:00",archived,archive));
            using var result = JsonDocument.Parse(archived.ToString());
            var report = result.RootElement;
            foreach (var id in new[]{"28","121","149","415"})
                Check.Equal("loaded",report.GetProperty("mainTables").GetProperty(id).GetString());
            var notice = report.GetProperty("notices").GetProperty("ClientText").GetProperty("Entries").GetProperty("10028");
            Check.Equal("植树节特使已经在《快乐家园》的入口处出现啦！大家快去寻找他直接获得经验奖励吧！",notice.GetProperty("TextRaw").GetString());
            Check.Equal(3,report.GetProperty("skippedKeys").GetProperty("28").GetProperty("Count").GetInt32());
            Check.Equal(1,report.GetProperty("skippedKeys").GetProperty("149").GetProperty("Count").GetInt32());
        }
        finally { dir.Delete(true); }
    }

    [Test] static void inspect_event_plan_and_reject_wrong_catalog()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var index = Path.Combine(dir.FullName,"index_list.txt");
            File.WriteAllText(index,"hdr\nevent\t3\tevents\t1\t1\t0\t1*0*0*0*0*4*4*4*4*0\n");
            File.WriteAllText(Path.Combine(dir.FullName,"events.txt"),"hdr\nE\t7\t1\t3\t3\t\t\t11*0\t23*0\t5\n");
            using var output = new StringWriter();
            const string at = "2024-01-01T12:00:00";
            Check.Equal(0,EventInspection.Run(dir.FullName,at,output));
            using var json = JsonDocument.Parse(output.ToString());
            Check.Equal("configured_window",json.RootElement.GetProperty("plan").GetProperty("Events")[0].GetProperty("Current").GetProperty("State").GetString());
            Check.Equal(1,json.RootElement.GetProperty("runtime").GetProperty("Events")[0].GetProperty("BeginRequests").GetInt32());
            bool rejected = false;
            try { EventInspection.Run(dir.FullName,at+"Z",TextWriter.Null); }
            catch (ArgumentException) { rejected = true; }
            Check.True(rejected);
            File.WriteAllText(index,"hdr\nequip\t3\tevents\t1\t1\t0\t1*0*5\n");
            try { EventInspection.Run(dir.FullName,at,TextWriter.Null); }
            catch (InvalidDataException e) when (e.Message == "unsupported event table registration") { return; }
            throw new Exception("Equipment schema accepted");
        }
        finally { dir.Delete(true); }
    }
}
