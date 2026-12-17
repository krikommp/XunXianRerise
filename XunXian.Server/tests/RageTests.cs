using XunXian.Gateway.Transport;
using XunXian.Protocol;
namespace Server;

static class RageTests
{
    [Test] static void decay_and_fury_retry_only_uncommitted_ticks()
    {
        var clock = new RageClock();
        List<long> applied = [];
        bool Accept(long value) { applied.Add(value); return true; }
        clock.Poll(0,25,3,false,0,Accept);
        Check.True(clock.Period == null);
        clock.Poll(0,25,1,false,0,Accept);
        clock.Poll(2,25,1,true,0,Accept);
        Check.Equal(1L,clock.Period!.Value);
        clock.StartFury(7,0.5,4);
        Check.True(!clock.Poll(8,25,1,false,8,_=>false));
        Check.Equal(1L,clock.Period.Value);
        Check.True(!clock.Poll(8,25,1,false,8,v=>applied.Count<2 && Accept(v)));
        Check.Equal(7.5,clock.FuryTick!.Value);
        Check.True(clock.Poll(8,25,1,false,8,Accept));
        Check.True(clock.FuryTick == null && applied.SequenceEqual([-10L,4,4,4]));
    }

    [Test] static void rage_capacity_bounds_and_wire_order()
    {
        byte[] Seed(int hp,int mode) => SavedPlayerState.UpdateAttributes(SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]),new Dictionary<int,int>{{7,hp},{33,mode},{9,20},{14,60}});
        var save = Seed(1,2);
        Check.True(RageChange.Apply(save,9,-5,1)==null);
        var change = RageChange.Apply(save,9,-5,2)!;
        Check.Equal("71B609000F000000",Convert.ToHexString(WorldNoticeCodec.Encode(change.Attribute!)));
        Check.Equal("718509000A1900"+new string('0',24),Convert.ToHexString(WorldNoticeCodec.Encode(change.Broadcast!)));
        Check.Equal(15,SaveDocument.Parse(change.Save).Cells(10)[9]);
        foreach(var other in new[]{Seed(0,2),Seed(1,1)}) Check.True(RageChange.Apply(other,9,5,0)!.Save==other);
        var full = RageChange.Apply(save,9,long.MaxValue,2)!.Save;
        Check.Equal(60,SaveDocument.Parse(full).Cells(10)[9]);
        Check.True(RageChange.Apply(full,9,1,0)!.Attribute==null);
        Check.Equal(0,SaveDocument.Parse(RageChange.Apply(full,9,long.MinValue,2)!.Save).Cells(10)[9]);
    }
}
