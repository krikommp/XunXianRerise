using Server;
using XunXian.Gameplay.Inventory;
using XunXian.Resources.Tables;

namespace XunXian.Gameplay.Practice;

public sealed record TrainingChallengeRequest(string RequestToken, int Career, int Stage = 0, int Boost = 0);

public static class TrainingRoster
{
    public static int? TrainingWeapon(int career) =>
        career is 1 or 2 ? 59729 : null;

    public static void ValidateTemplate(byte[] blob, int career, TableManager tables)
    {
        var doc = SaveDocument.Parse(blob);
        var attrs = doc.Cells(10);
        if (attrs.GetValueOrDefault(42) != career || attrs.GetValueOrDefault(1) != 100 || attrs.GetValueOrDefault(0) != 57)
            throw new InvalidOperationException($"incorrect training template for career {career}");

        var (units, _) = SavedInventory.Read(blob);
        var skills = doc.Cells(16);
        if (!skills.ContainsKey(15) || !skills.ContainsKey(42))
            throw new InvalidOperationException($"incorrect skill bindings for career {career}");
        _ = units;
        _ = tables;
    }
}
