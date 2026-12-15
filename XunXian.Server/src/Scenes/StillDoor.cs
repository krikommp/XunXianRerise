using System.Text;

namespace Server;

public sealed record StillDoorResult(int State, bool Applied, string Status);

public static class StillDoor
{


    private static string? Field(ResourceCatalog catalog, int table, int key, int column)
    {
        var result = catalog.Lookup(table, key, column);
        if (table == 504 && result.Status is "not_registered" or "missing_key") return "";
        if (result.Status is not ("ok" or "empty")) return null;
        return result.Text;
    }

    private static int? Number(string? value) => value switch
    {
        null => null, "" => 0, _ => KeyIndex.Decimal(value)
    };

    private static (string Name, int State)? Request(ResourceCatalog catalog, int template)
    {
        if (Number(Field(catalog, 87, template, 4)) != 7 ||
            Field(catalog, 87, template, 5) is not string leaves ||
            KeyIndex.Decimal(leaves.Split('*', 2)[0]) is not int leaf ||
            Field(catalog, 503, leaf, 2) is not { Length: > 0 } name ||
            Number(Field(catalog, 503, leaf, 3)) is not int key) return null;

        if (key == 0) return (name, 0);
        return Number(Field(catalog, 504, key, 3)) is int state ? (name, state) : null;
    }

    public static StillDoorResult Apply(ResourceCatalog catalog, int template, SceneDoorState? doors)
    {
        if (Request(catalog, template) is not { } request) return new(0, false, "door_request_failed");
        // The still receives its state before the scene attempts to update the mesh.
        if (doors == null) return new(request.State, false, "door_application_failed");
        try
        {
            doors.DoorByName(request.Name, closed: request.State == 0);
            return new(request.State, true, "door_state_applied");
        }
        catch (Exception ex) when (ex is KeyNotFoundException or InvalidOperationException or ArgumentException)
        {
            return new(request.State, false, "door_application_failed");
        }
    }
}
