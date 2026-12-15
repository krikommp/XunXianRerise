using System.Text.Json;
namespace Server;

static class SavedStateTests
{
    static byte[] Sample()
    {
        var blob = SaveWriter.EncodePlayerSave(1, 7);
        blob = SavedPlayerState.UpdateAttributes(blob, new Dictionary<int,int>{{7,200},{8,-123}});
        blob = SavedPlayerState.UpdateBitFlags(blob, new Dictionary<int,bool>{{8,true},{10,true},{1023,true}});
        return SavedPlayerState.UpdateDwordFlags(blob, new Dictionary<int,uint>{{255,uint.MaxValue}});
    }

    [Test] static void python_delta_vector_and_repeated_updates()
    {
        var blob = Sample();
        Check.Equal("000b000b0001040001000000000000000105000700000000000000200a00232008c800000085ffffff21200f0022080522f5018021201300220104ffffffff21ff", Convert.ToHexStringLower(blob));
        Check.True(ReferenceEquals(blob, SavedPlayerState.UpdateDwordFlags(blob, new Dictionary<int,uint>{{255,uint.MaxValue}})));
        blob = SavedPlayerState.UpdateBitFlags(blob, new Dictionary<int,bool>{{8,false},{9,true}});
        var save = SaveDocument.Parse(blob);
        Check.True(SavedPlayerState.UnlockedFlags(save).SetEquals([9,10,1023]));
        Check.Equal(-123, save.Cells(10)[8]);
        using var summary = JsonDocument.Parse(SaveInspection.Describe(blob));
        Check.Equal(200, summary.RootElement.GetProperty("health").GetInt32());
        Check.Equal(3, summary.RootElement.GetProperty("enabledBits").GetInt32());
    }

    [Test] static void saved_expression_checks_owner_health_and_unlock_after_reopen()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var log = Path.Combine(dir.FullName,"world");
            var path = Path.Combine(dir.FullName,"role");
            File.WriteAllBytes(path, Sample());
            using (var first = new World(log))
            {
                Check.Equal("OK", first.Execute("create-basic 1 7 0 0"));
                Check.Equal("OK 1", first.Execute("enter 1 7 0"));
            }
            using var w = new World(log);
            Check.Equal("OK 2", w.Execute("enter 1 7 1"));
            var blob = File.ReadAllBytes(path);
            bool Apply(byte[] data, int flag) => w.TrySavedExpression(1,2,new IdleExpression(flag,[1,2,3,4]),SaveDocument.Parse(data),0);
            Check.True(!Apply(blob,9));
            Check.True(!Apply(SavedPlayerState.UpdateAttributes(blob, new Dictionary<int,int>{{7,0}}),8));
            var foreign = blob.ToArray();
            foreign[SaveDocument.Parse(blob).ScalarOffset(5)!.Value] = 8;
            Check.True(!Apply(foreign,8));
            Check.True(Apply(blob,8));
            Check.True(w.VisibleExpressions(1,2,0).Single().Idle != null);
        }
        finally { dir.Delete(true); }
    }
}
