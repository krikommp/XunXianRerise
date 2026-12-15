using System.Text.Json;

namespace Server;

static class NoticeReferenceTests
{
    static JsonElement[] ReadRows(string directory, string file, int count)
    {
        var rows = File.ReadLines(Path.Combine(directory, file))
            .Select(line => JsonSerializer.Deserialize<JsonElement>(line)).ToArray();
        Check.Equal(count, rows.Length, file);
        return rows;
    }

    static ScheduleRow EventRow(JsonElement row)
    {
        // JSONL stores begin, step, end. The event table stores begin, end, step.
        int id = row[1].GetInt32();
        return new(id, "world_event.txt", row[0].GetInt32(),
            ["", id.ToString(), row[2].GetString()!, "3", "", "", "", "", "", "",
             row[3].GetString()!, row[7].GetString()!, row[5].GetString()!, "0"]);
    }

    static void CheckPhase(NoticeEvent item, JsonElement row, string phase, int offset, int column)
    {
        string context = $"event {item.EventId} line {item.Line} {phase}";
        var field = item.Notices[phase];
        string raw = row[offset].GetString()!;
        var ids = row[offset + 1];
        Check.Equal(column, field.Column, context);
        Check.Equal(raw, field.Raw, context);
        Check.Equal(ids.GetArrayLength(), field.Candidates.Count, context);
        var tokens = raw.Split('*');
        for (int i = 0; i < field.Candidates.Count; i++)
        {
            int id = ids[i].GetInt32();
            var expected = new NoticeCandidate(i, tokens[i], id, id & 0xffff, "configured_scope");
            Check.Equal(expected, field.Candidates[i], context);
        }
    }

    [Test]
    static void NoticeReference()
    {
        string? directory = Environment.GetEnvironmentVariable("XX_NOTICE_REFERENCE");
        string? root = Environment.GetEnvironmentVariable("XX_MAIN_ROOT");
        JsonElement[] events, texts;
        if (string.IsNullOrWhiteSpace(directory))
        {
            // Synthetic events use archived keys so XX_MAIN_ROOT also works independently.
            events = JsonSerializer.Deserialize<JsonElement[]>("""
                [[7,42,"0","14062*10028",[14062,10028],"10028",[10028],"",[]],
                 [9,12,"1","",[],"",[],"79598",[79598]]]
                """)!;
            texts = JsonSerializer.Deserialize<JsonElement[]>("""
                [[10028,4798,["10028","植树节特使已经在《快乐家园》的入口处出现啦！大家快去寻找他直接获得经验奖励吧！","100",""]],
                 [14062,5823,["14062","斗神坛竞技大会的新赛季开始了。请众位仙友做好准备","100",""]]]
                """)!;
        }
        else
        {
            events = ReadRows(directory, "ordered-type-3-notices.jsonl", 581);
            texts = ReadRows(directory, "matched-client-text.jsonl", 31);
        }

        var definitions = texts.Select(row => new ScheduleRow(row[0].GetInt32(), "etc/text.txt",
            row[1].GetInt32(), row[2].Deserialize<string[]>()!)).ToArray();
        var clientText = string.IsNullOrWhiteSpace(root)
            ? new ScheduleTable(definitions, 0, [0, 1, 0])
            : EventMainTables.Load(root).ClientText ?? throw new InvalidDataException($"Missing table 28 under {root}");
        var table = new ScheduleTable(events.Select(EventRow), 1, Enumerable.Repeat(4, 14).ToArray());
        var report = WorldEventNotices.Index(table, clientText: clientText);
        Check.Equal("loaded", report.Status);
        Check.Equal(events.Length, report.Events.Count);
        for (int i = 0; i < events.Length; i++)
        {
            var row = events[i];
            var item = report.Events[i];
            Check.Equal(row[0].GetInt32(), item.Line);
            Check.Equal(row[1].GetInt32(), item.EventId);
            Check.Equal(row[2].GetString(), item.EnabledRaw);
            CheckPhase(item, row, "begin", 3, 10);
            CheckPhase(item, row, "step", 5, 12);
            CheckPhase(item, row, "end", 7, 11);
        }

        var index = report.ClientText!;
        Check.Equal("loaded", index.Status);
        Check.True(index.Entries.Keys.Order().SequenceEqual(definitions.Select(d => d.EventId).Order()),
            "Client text keys differ from matched definitions");
        foreach (var definition in definitions)
        {
            int key = definition.EventId;
            string context = $"client text {key}";
            var entry = index.Entries[key];
            Check.Equal(key.ToString(), definition.Cells[0], context);
            Check.Equal("resolved", entry.State, context);
            Check.Equal(definition.Line, entry.Line, context);
            Check.Equal(definition.Cells[1], entry.TextRaw, context);
            Check.Equal(definition.Cells[1], entry.TextRead, context);
            Check.Equal(definition.Cells[2], entry.DisplayColumnsRaw!["2"], context);
            Check.Equal(definition.Cells[3], entry.DisplayColumnsRaw["3"], context);
        }
    }
}
