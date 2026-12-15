using System.Text.Json;

namespace Server;

public static class SaveInspection
{
    public static string Describe(byte[] blob)
    {
        var saved = SaveDocument.Parse(blob);
        var inventory = SavedInventory.Read(blob);
        var attributes = saved.Cells(10);
        return JsonSerializer.Serialize(new
        {
            version = 11, bytes = blob.Length, scene = saved.Scalar(28),
            attributeCount = attributes.Count, health = attributes.TryGetValue(7, out int hp) ? hp : (int?)null,
            enabledBits = SavedPlayerState.UnlockedFlags(saved).Count,
            items = inventory.Units.Count, boxes = inventory.Capacities.Count,
            skills = SavedSkills.ReadPlayerSkills(blob).Count, quests = SavedQuests.ReadUnits(blob).Count
        });
    }

    public static int Run(string path)
    {
        using var input = File.OpenRead(path);
        if (input.Length > SaveDelta.Limit) throw new InvalidDataException("PLAYER_STREAM_LENGTH");
        byte[] blob = new byte[input.Length];
        input.ReadExactly(blob);
        Console.WriteLine(Describe(blob));
        return 0;
    }
}
