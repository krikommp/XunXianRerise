namespace Server;

static class SceneProgressTests
{
    // player_save_codec.py: append unit, set status, grant skill, update progress.
    const string Active = "000b000b000101000000803f010200000000400103000000404001040001000000000000000105000700000000000000011c00470001240009104d0013000f2c017b00000000000000000000000000000011200b002231010121104b001301005700030011104d0012000f2c017b00000000000000000000006400000011ff";

    [Test] static void progress_and_skill_replay_match_python()
    {
        var dir = Directory.CreateTempSubdirectory();
        try
        {
            var template = new SceneTemplate(71,9,4);
            using (var scene = new SavedScene(dir.FullName,template,1))
            {
                scene.Import(SaveWriter.EncodePlayerSave(1,7,sceneId:71,gzsIndex:9,positionXyz:[1,2,3]));
                var m = scene.Enter(1,7);
                Check.Equal("ERR QUEST_NOT_ACTIVE",scene.SetQuestProgress(m,0,1,300,2,100));
                Check.Equal("OK 1",scene.AddQuestUnit(m,0,1,300,123,15));
                Check.Equal("ERR world:OperationConflict",scene.GrantSkill(m,1,1,87,3));
                Check.Equal("OK 2",scene.SetQuestStatus(m,1,2,300,1));
                Check.Equal("ERR SKILL_RANK",scene.GrantSkill(m,2,3,87,0));
                Check.Equal("OK 3",scene.GrantSkill(m,2,3,87,3));
                Check.Equal("OK 4",scene.SetQuestProgress(m,3,4,300,2,100));
                Check.Equal(Active,Convert.ToHexStringLower(scene.Snapshot(m)));
            }
            using (var scene = new SavedScene(dir.FullName,template,1))
            {
                var m = scene.Enter(1,7);
                Check.Equal("OK 3",scene.GrantSkill(m,2,3,87,3));
                Check.Equal(Active,Convert.ToHexStringLower(scene.Snapshot(m)));
                Check.Equal("OK 5",scene.RemoveQuestUnit(m,4,5,300));
            }
            using var final = new SavedScene(dir.FullName,template,1);
            var restored = final.Snapshot(final.Enter(1,7));
            Check.Equal(Active[..^2]+"104d00142c0111ff",Convert.ToHexStringLower(restored));
            Check.Equal(1,SavedQuests.ReadStatus(restored,300));
            Check.Equal(3,SavedSkills.ReadPlayerSkills(restored)[87]);
        }
        finally { dir.Delete(true); }
    }
}
