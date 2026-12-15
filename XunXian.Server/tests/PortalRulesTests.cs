using System.Buffers.Binary;
namespace Server;

static class PortalRulesTests
{
    static byte[] Fallen() => Convert.FromHexString("000b000b0001040001000000000000000105000700000000000000200a0022080a00000023081432000000140000001e0000000100000063000000220428000000230408050000000600000022040300000022680100000021200a0022200000000021011e002a00ff");
    static readonly HashSet<int> Levels = [10];

    [Test] static void portal_matches_original_formulas_and_save_bytes()
    {
        var gear = new Dictionary<int,int>{{1,3},{2,4},{3,5}};
        var result = RevivalLocation.Relive(Fallen(),a=>VitalLimits.ForPortal(a,gear),Levels);
        Check.Equal((535,246,20),(result.HealthLimit,result.ManaLimit,result.StaminaLimit));
        Check.Equal("000b000b0001040001000000000000000105000700000000000000200a0022080a00000023081432000000140000001e0000000100000063000000220428000000230408050000000600000022040300000022680100000021200a0022200000000021011e000000200a002320086b0000003100000022040400000021ff",Convert.ToHexStringLower(result.Save));
        foreach (var (index,value) in new[]{(33,2),(42,10)})
        {
            var input = SavedPlayerState.UpdateAttributes(Fallen(),new Dictionary<int,int>{{index,value}});
            var disabled = RevivalLocation.AtPortal(input,Levels,(_,_)=>null);
            Check.Equal(0,disabled.ManaLimit);
            Check.Equal(0,SaveDocument.Parse(disabled.Save).Cells(10)[8]);
        }
        try { RevivalLocation.AtPortal(SaveWriter.EncodePlayerSave(safeAtbs:new Dictionary<int,int>{{1,10}}),Levels,(_,_)=>null); }
        catch(InvalidDataException e) when(e.Message=="not a fallen starter") { return; }
        throw new Exception("Absent HP was accepted");
    }

    [Test] static void portal_replay_does_not_requery_equipment()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var scene = new SceneTemplate(71,9,4);
            var gear = new byte[140];
            BinaryPrimitives.WriteUInt16LittleEndian(gear.AsSpan(2),40);
            BinaryPrimitives.WriteUInt64LittleEndian(gear.AsSpan(4),99);
            var cells = Enumerable.Repeat("",50).ToArray();
            cells[2]="200"; cells[21]="3"; cells[24]="4"; cells[23]="5";
            var rules = new PortalRules(Levels,(t,k)=>t==41 && k==40 ? cells : null);
            byte[] Seed() => SavedInventory.Seed(SavedLocation.RelocatePlayerSave(Fallen(),71,9,[1,2,3]),[new InventoryUnit(gear).At(1800).WithQuantity(1)],new Dictionary<int,int>{{9,20}});
            Check.Equal(505,RevivalLocation.AtPortal(Seed(),Levels,rules.Row).HealthLimit);
            gear[14]=1;
            var seed = Seed();
            var expected = RevivalLocation.AtPortal(seed,Levels,rules.Row);
            Check.Equal(535,expected.HealthLimit);
            using (var world = new SavedScene(dir.FullName,scene,1))
            {
                world.Import(seed);
                var member=world.Enter(1,7);
                Check.Equal("OK 1",world.ReviveAtPortal(member,0,77,rules));
                Check.Equal("ERR not a fallen starter",world.ReviveAtPortal(member,1,78,rules));
                Check.True(world.Snapshot(member).SequenceEqual(expected.Save));
            }
            using var restored = new SavedScene(dir.FullName,scene,1);
            var player = restored.Enter(1,7);
            Check.Equal("OK 1",restored.ReviveAtPortal(player,0,77,new(Levels,(_,_)=>throw new Exception("recalculated"))));
            Check.True(restored.Snapshot(player).SequenceEqual(expected.Save));
        }
        finally { dir.Delete(true); }
    }
}
