using System.Text;

namespace Server;

static class EventTableReaderTests
{
    const string Types = "1*0*0*0*0*4*4*4*4*0*4*4*4*4*4*4*0*0*0*0*0*4";

    [Test] static void event_members_preserve_order_duplicates_and_source()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            File.WriteAllText(Path.Combine(dir.FullName, "index_list.txt"), $"hdr\nevent\t73\tfirst*second\t1\t1\t0\t{Types}\n");
            File.WriteAllText(Path.Combine(dir.FullName, "first.txt"), "hdr\n" +
                "\"one\t\"\"quoted\"\"\nlabel\"\t\"7\"\t1\t5\t3\t\t\t11*0\t23*0\t\n" +
                "two\t8\t1\t3\t3\t\t\t11*0\t23*0\t\n", Encoding.Unicode);
            File.WriteAllText(Path.Combine(dir.FullName, "second.txt"), "hdr\nthree\t7\t0\t7\t3\t\t\t\t\t\n");
            var table = EventTableReader.Load(dir.FullName, 73);
            Check.Equal(Types, string.Join("*", table.ColumnTypes));
            Check.True(table.OrderedRows.Select(r => r.EventId).SequenceEqual([7, 8, 7]));
            Check.Equal("one\t\"quoted\"\nlabel", table.OrderedRows[0].Cells[0]);
            Check.Equal(10, table.OrderedRows[0].Cells.Count);
            Check.True(table.OrderedRows.Select(r => (r.Path, r.Line)).SequenceEqual(
                [("first.txt", 3), ("first.txt", 4), ("second.txt", 2)]));
            var report = WorldEventSchedule.Report(table);
            Check.Equal("loaded", report.Status);
            Check.Equal("event_ambiguous", report.Events.Single(e => e.EventId == 7).Status);
            var runtime = new WorldEventRuntime().Initialize(table, new DateTime(2014, 1, 5, 11, 0, 0));
            Check.True(runtime.Events.Select(e => (e.EventId, e.EventType)).SequenceEqual([(7, 5), (8, 3), (7, 7)]));
            Check.Equal(1, runtime.Events[1].BeginRequests);
        }
        finally { dir.Delete(true); }
    }

    [Test] static void event_reader_rejects_invalid_registration_and_rows()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            void Reject(string types, string row)
            {
                File.WriteAllText(Path.Combine(dir.FullName, "index_list.txt"), $"hdr\nevent\t73\tfirst\t1\t1\t0\t{types}\n");
                File.WriteAllText(Path.Combine(dir.FullName, "first.txt"), "hdr\n" + row);
                try { EventTableReader.Load(dir.FullName, 73); }
                catch (InvalidDataException) { return; }
                throw new Exception("Expected invalid event table");
            }
            const string valid = "label\t7\t1\t3\t3\t\t\t\t\t";
            Reject("1", valid);
            Reject(Types.Replace('4', '0'), valid);
            Reject(Types + "*bad", valid);
            Reject(Types, valid.Replace('7', 'x'));
            Reject(Types, valid.Replace('3', 'x'));
            Reject(Types, "label\t7");
            Reject(Types, "\"unterminated");
        }
        finally { dir.Delete(true); }
    }

    [Test] static void ordinary_wrong_table_registration_is_not_accepted()
    {
        try { EventTableReader.Load(Check.ResourceRoot, 23); }
        catch (InvalidDataException) { return; }
        throw new Exception("Expected invalid event registration");
    }
}
