using XunXian.Gateway.Transport;
using XunXian.Protocol;

namespace Server;

static class SkillCooldownTests
{
    [Test] static void expiry_respects_announcement_order_capacity_and_entry()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            using var scene = new SavedScene(dir.FullName,new(71,9,4),1);
            scene.Import(SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]));
            var m = scene.Enter(1,7);
            var groups = m.Cooldowns;
            Check.True(!groups.Announce(33,20,1,0,3,out _));
            Check.True(groups.Announce(0,20,1,1,3,out var empty) && empty==null);
            foreach (ushort group in new ushort[]{33,7,22})
                Check.True(groups.Announce(group,20,1,1,3,out _));
            Check.Equal(0,scene.ExpireCooldowns(m,21-1e-6,3).Length);
            var due = scene.ExpireCooldowns(m,21-1e-9,2);
            Check.True(due.Select(p=>(int)WorldNoticeCodec.Encode(p)[3]).SequenceEqual([33,7]));
            Check.True(groups.Contains(22));
            scene.Leave(m);
            Check.True(!scene.Enter(1,7).Cooldowns.Contains(22));
        }
        finally { dir.Delete(true); }
    }
}
