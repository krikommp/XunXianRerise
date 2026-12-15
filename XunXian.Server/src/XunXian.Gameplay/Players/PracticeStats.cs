namespace Server;

public static class PracticeStats
{
    static readonly int[] GrowthAttributes = [3, 4, 6, 5, 12, 13];

    public static byte[] TrainingStats(Func<int, int, IReadOnlyList<string>?> row, byte[] blob, int level)
    {
        var attrs = new Dictionary<int, int>(SaveDocument.Parse(blob).Cells(10));
        int first = 7 + GrowthAttributes.Length * (attrs[33] - 1);
        // Practice growth leaves unallocated bonus points alone.
        for (int key = 1; key < level; key++)
        {
            var cells = row(32, key) ?? throw new InvalidDataException($"Missing table 32 row {key}");
            int column = first;
            foreach (int index in GrowthAttributes)
                attrs[index] = attrs.GetValueOrDefault(index) + EquipmentRuntime.Optional(cells[column++]);
        }

        attrs[1] = level;
        var equipment = EquipmentRuntime.FlatEquipmentAttributes(row, blob);
        attrs[7] = 10 * (attrs[4] + equipment[1]) + attrs[12];
        if (attrs[33] == 2 || attrs[42] == 10)
            attrs[13] = 0;
        else
            attrs[8] = 10 * attrs[5] + attrs[13];
        // Arithmetic shift matches Python floor division even for negative odd values.
        attrs[10] = (attrs[6] >> 1) + attrs[15];
        return SavedPlayerState.UpdateAttributes(blob, attrs);
    }
}
