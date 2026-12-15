using Server;
using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Practice;

public static class FieldPractice
{
    public static IReadOnlyList<int> TrainingSkills(TableManager manager, int career, int level)
    {
        var row = manager.Table(153).Row(career).Cells;
        var skills = new List<int>();
        if (row.Length > 2 && !string.IsNullOrWhiteSpace(row[2]))
        {
            foreach (var part in row[2].Split('*', StringSplitOptions.RemoveEmptyEntries))
            {
                if (int.TryParse(part, out int id) && id > 0) skills.Add(id);
            }
        }
        return skills;
    }

    public static byte[] ApplyTrainingStats(TableManager manager, byte[] blob, int level)
    {
        var row = manager.Table(32).Row(level).Cells;
        int hp = TableReader.ParseInt(string.IsNullOrWhiteSpace(row[7]) ? "100" : row[7]);
        int mp = TableReader.ParseInt(string.IsNullOrWhiteSpace(row[8]) ? "100" : row[8]);
        return SavedPlayerState.UpdateAttributes(blob, new Dictionary<int, int>
        {
            [1] = level,
            [7] = hp,
            [8] = mp,
        });
    }
}
