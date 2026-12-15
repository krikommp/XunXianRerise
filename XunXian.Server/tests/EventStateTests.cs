using System.Text.Json;
using System.Security.Cryptography;
namespace Server;

static class EventStateTests
{
    static readonly int[] Types = [1,0,0,0,0,4,4,4,4,0];
    static readonly DateTime At = new(2024,1,1,12,0,0);

    [Test] static void state_preserves_unknown_disabled_and_requested_order()
    {
        ScheduleRow Row(int id,string flag) => new(id,"events",id,["e",id.ToString(),flag,"3","3","","","12*0","13*0","5"]);
        var table = new ScheduleTable([Row(1,"1"),Row(2,"0"),Row(3,"?"),Row(4,"1"),Row(4,"1")],1,Types);
        var report = WorldEventState.Report(table,At,[4,5,1,2,3,1]);
        Check.Equal("loaded",report.Status);
        Check.True(!report.RuntimeStateObserved);
        Check.True(report.Events.Select(e=>e.EventId).SequenceEqual([4,5,1,2,3,1]));
        Check.Equal("event_ambiguous",report.Events[0].JoinInputs.Status);
        Check.Equal("event_missing",report.Events[1].Calendar.Status);
        Check.True(report.Events.Take(2).All(e=>e.Checks==null));
        Check.True(report.Events[2].Checks!.EnabledAndScheduleMatch == true);
        Check.True(report.Events[3].Checks!.EnabledAndScheduleMatch == false);
        Check.True(report.Events[4].Checks!.EnabledAndScheduleMatch == null);
        Check.Equal(new EventChecks(true,false),WorldEventState.Report(table,At.AddHours(1),[1]).Events.Single().Checks);
        Check.Equal("event_inputs_unavailable",WorldEventState.Report(null,At).Status);
    }

    [Test] static void participation_vectors()
    {
        string? path = Environment.GetEnvironmentVariable("XX_EVENT_REFERENCE");
        string[] lines = ["[2,5,\"5\",5,\"integer\",5,14,\"1\",\"integer\",1,\"script\"]", "[3,6,\"6\",6,\"integer\",6,14,\"abc\",\"noninteger\",null,\"target_unclassified\"]"];
        if (path != null)
        {
            Check.Equal("f1006c14781b1a5897b05351d9a8468a2eb33fd1dbb10b86481bb6a08b2bf831",Convert.ToHexStringLower(SHA256.HashData(File.ReadAllBytes(path))));
            lines = File.ReadAllLines(path);
            Check.Equal(827,lines.Length);
        }
        var events = new List<ScheduleRow>();
        var activities = new Dictionary<int,ScheduleRow>();
        var expected = new List<string>();
        foreach (var line in lines)
        {
            using var doc = JsonDocument.Parse(line);
            var row = doc.RootElement;
            var cells = Enumerable.Repeat("",18).ToArray();
            cells[17] = row[2].GetString()!;
            events.Add(new(row[1].GetInt32(),"events",row[0].GetInt32(),cells));
            if (row[5].ValueKind==JsonValueKind.Number)
            {
                int id = row[3].GetInt32();
                activities[id] = new(id,"activities",row[5].GetInt32(),["","","","","","","",row[7].GetString()!]);
            }
            expected.Add(row[10].GetString()!);
        }
        var results = WorldEventScripts.Report(new(events,1,Types),activities:new(activities.Values,1,new int[8])).Events;
        Check.Equal(lines.Length,results.Count);
        for (int i=0;i<results.Count;i++)
        {
            var p=results[i].Participation!;
            Check.Equal(events[i].EventId,results[i].EventId);
            if (expected[i]=="target_unclassified")
            {
                Check.Equal("no_decimal_prefix",p.Method!.Conversion);
                Check.Equal("notify",p.Status);
            }
            else if (expected[i]=="missing_row") Check.Equal("description_zero",p.Status);
            else Check.Equal(expected[i],p.Status);
        }
    }
}
