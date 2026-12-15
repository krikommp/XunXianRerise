using Server;
using XunXian.Persistence;
using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Practice;

public static class FieldPractice
{
    public static IReadOnlyList<int> TrainingSkills(TableManager manager, int career, int level) =>
        CareerTableRow.Read(manager, career).InitialSkills.Where(id => id > 0).ToArray();

    public static byte[] ApplyTrainingStats(TableManager manager, byte[] blob, int level)
    {
        var row = LevelTableRow.Read(manager, level);
        return SavedPlayerState.UpdateAttributes(blob, new Dictionary<int, int>
        {
            [PlayerAttributeIds.Level] = level,
            [PlayerAttributeIds.Health] = row.BaseHealth,
            [PlayerAttributeIds.Mana] = row.BaseMana,
        });
    }
}
