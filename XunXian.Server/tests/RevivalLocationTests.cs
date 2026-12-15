namespace Server;

static class RevivalLocationTests
{
    static readonly byte[] Fallen = Convert.FromHexString(
        "000b000b0001040001000000000000000105000700000000000000200a0022080a00000023080c32000000140000001e000000220463000000220428000000230408050000000600000022040300000021200a00232008c90000009001000022042d01000021200b0022043021200a0022200000000021ff");
    const string Expected = "000b000b0001040001000000000000000105000700000000000000200a0022080a00000023080c32000000140000001e000000220463000000220428000000230408050000000600000022040300000021200a00232008c90000009001000022042d01000021200b0022043021200a0022200000000021200a00232008140000003e00000022042100000021ff";

    [Test] static void relive_matches_python_save_bytes_and_reports_only_changes()
    {
        var result=RevivalLocation.Relive(Fallen,_=>(100,310,165),new HashSet<int>{10});
        Check.Equal(Expected,Convert.ToHexStringLower(result.Save));
        Check.Equal(3,result.Changes.Count);
        Check.True(result.Changes.Select(c=>c.Index).SequenceEqual([7,8,10]));
        Check.True(result.Changes.Select(c=>c.Value).SequenceEqual([20,62,33]));
        Check.Equal(100,result.HealthLimit);
        Check.Equal(310,result.ManaLimit);
        Check.Equal(165,result.StaminaLimit);
        Check.Equal((ushort)0,Convert.ToUInt16(SaveDocument.Parse(result.Save).Scalar(30)));
    }

    [Test] static void relive_rejects_nonfallen_or_unverified_level_without_changing_save()
    {
        foreach(var bad in new[]
        {
            SavedPlayerState.UpdateAttributes(Fallen,new Dictionary<int,int>{{7,1}}),
            SavedPlayerState.UpdateAttributes(Fallen,new Dictionary<int,int>{{1,99}})
        })
        {
            bool failed=false;
            try { RevivalLocation.Relive(bad,_=>(100,310,165),new HashSet<int>{10}); }
            catch(InvalidDataException ex) when(ex.Message=="not a fallen starter") { failed=true; }
            Check.True(failed);
        }
    }

    [Test] static void unchanged_values_and_dead_area_clear_are_idempotent()
    {
        var save=SavedPlayerState.UpdateAttributes(Fallen,new Dictionary<int,int>{{7,0},{8,62},{10,33}});
        save=SavedLocation.SetDeadArea(save,0);
        var result=RevivalLocation.Relive(save,_=>(100,310,165),new HashSet<int>{10});
        Check.Equal(1,result.Changes.Count);
        Check.Equal(7,result.Changes[0].Index);
        Check.Equal(20,result.Changes[0].Value);
    }
}
