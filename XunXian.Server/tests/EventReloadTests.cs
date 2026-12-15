namespace Server;

static class EventReloadTests
{
    const long Stamp = 1_700_000_000;
    const string Enabled = "hdr\nevent\t5\t1\t5\t3\t\t\t11*0\t23*0\t\n";
    const string Disabled = "hdr\nevent\t5\t0\t5\t3\t\t\t11*0\t23*0\t\n";

    static void Write(string path, string text, long seconds, int milliseconds = 0)
    {
        File.WriteAllText(path, text);
        File.SetLastWriteTimeUtc(path, DateTimeOffset.FromUnixTimeSeconds(seconds).UtcDateTime.AddMilliseconds(milliseconds));
    }

    [Test] static void event_watch_consumes_one_deadline_and_reconciles_only_accepted_changes()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            File.WriteAllText(Path.Combine(dir.FullName,"index_list.txt"),"hdr\nevent\t3\tworld_event\t1\t1\t0\t1*0*0*0*0*4*4*4*4*0\n");
            string path = Path.Combine(dir.FullName,"world_event.txt");
            Write(path, Enabled, Stamp);
            var table = new WorldEventReload(dir.FullName);
            var at = new DateTime(2024,1,1,10,0,0);
            var watch = new ResidentEventWatch(table,path,2,at);
            var timer = watch.LastCheck.Runtime!.Events.Single().Timers.Single();
            var clock = new WorldClock();
            Frame Tick(uint ms, bool pause = false) => clock.Advance(ms,false,pause,null,null);
            Check.True(watch.Advance(Tick(0),at) == null);
            Write(path,"hdr\n\"bad",Stamp+1);
            Check.True(watch.Advance(Tick(80,true),at) == null);
            var failed = watch.Advance(Tick(280),at)!;
            Check.Equal(2UL,failed.WorldStep);
            Check.Equal("rejected",failed.Reload.State);
            Check.True(failed.Runtime == null);
            Check.Equal(4UL,watch.NextCheckStep);
            Check.True(watch.Advance(Tick(280),at) == null);
            Write(path,Disabled,Stamp+2);
            var accepted = watch.Advance(Tick(320),at)!;
            Check.Equal(4UL,accepted.WorldStep);
            Check.Equal(3UL,watch.Checks);
            Check.Equal("changed",table.Plan(at).Events.Single().Change);
            Check.Equal(WorldEventRuntime.Inactive,accepted.Runtime!.Events.Single().State);
            Check.True(accepted.Runtime.Trace!.Any(t=>t.Action=="cancel_timer" && t.HandleId==timer.HandleId));
        }
        finally { dir.Delete(true); }
    }

    [Test] static void reload_tracks_observed_seconds_separately_from_accepted_table()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            File.WriteAllText(Path.Combine(dir.FullName, "index_list.txt"),
                "hdr\nevent\t3\tworld_event\t1\t1\t0\t1*0*0*0*0*4*4*4*4*0*4*4*4*4*4*4*0*0*0*0*0*4\n");
            Write(Path.Combine(dir.FullName, "world_event.txt"), Enabled, Stamp);
            var reload = new WorldEventReload(dir.FullName);
            var original = reload.Active;
            var path = Path.Combine(dir.FullName, "candidate.txt");

            void Expect(string state, bool requested, long accepted, long observed)
            {
                var result = reload.Check(path);
                Check.Equal(state, result.State);
                Check.Equal(requested, result.ReloadRequested);
                Check.Equal(accepted, reload.Mtime);
                Check.Equal(observed, reload.ObservedMtime);
            }

            Check.Equal("1", original.OrderedRows.Single().Cells[2]);
            Check.True(reload.Previous is null);
            Write(path, Disabled, 0);
            Expect("invalid_mtime", false, Stamp, Stamp);
            Write(path, Disabled, (long)int.MaxValue + 1);
            Expect("invalid_mtime", false, Stamp, Stamp);
            Write(path, Disabled, Stamp, 250);
            Expect("unchanged", false, Stamp, Stamp);
            Check.True(ReferenceEquals(original, reload.Active));
            Check.True(reload.Previous is null);

            Write(path, Disabled, Stamp + 1);
            Expect("replaced", true, Stamp + 1, Stamp + 1);
            var replacement = reload.Active;
            Check.Equal("0", replacement.OrderedRows.Single().Cells[2]);
            Check.True(ReferenceEquals(original, reload.Previous));
            File.Delete(path);
            Expect("missing", false, Stamp + 1, Stamp + 1);
            Check.True(ReferenceEquals(replacement, reload.Active));

            Write(path, "hdr\n\"unterminated\t5\t1\n", Stamp + 2);
            Expect("rejected", true, Stamp + 1, Stamp + 2);
            Check.True(ReferenceEquals(replacement, reload.Active));
            Check.True(ReferenceEquals(original, reload.Previous));
            Write(path, Enabled, Stamp + 2);
            Expect("unchanged", false, Stamp + 1, Stamp + 2);
            Check.True(ReferenceEquals(replacement, reload.Active));
            Check.Equal("0", reload.Active.OrderedRows.Single().Cells[2]);

            Write(path, Enabled, Stamp - 2);
            Expect("replaced", true, Stamp - 2, Stamp - 2);
            Check.Equal("1", reload.Active.OrderedRows.Single().Cells[2]);
            Check.True(ReferenceEquals(replacement, reload.Previous));
        }
        finally { dir.Delete(true); }
    }
}
