namespace Server;

static class OnlineWorldTests
{
    internal static void Verify(ResourceCatalog catalog, string root)
    {
        var tables = catalog.OpenTableManager([82, 83, 88, 121, 123, 500, 505]);
        var maps = new WorldMaps(catalog, tables, root);
        var world = new OnlineWorld { Maps = maps };
        world.Enter(300, 1);
        var actors = world.Npcs.ToArray();
        Console.WriteLine($"SCENE actors={actors.Length} combat={actors.Count(n => n.Attackable)}");
        Check.True(actors.Length >= 47);
        Check.True(actors.All(n => n.NavId != 0 && n.SceneId == 300 && n.Line == 1));
        world.Enter(300, 1);
        Check.Equal(actors.Length, world.Npcs.Count);
        world.Enter(300, 2);
        Check.Equal(world.Npcs.Count, world.Npcs.Select(n => n.ObjectId).Distinct().Count());
        var target = actors.First(n => n.Attackable && n.RespawnSeconds > 0);
        world.Defeat(target, 10);
        Check.True(!target.Alive);
        world.Tick(10 + target.RespawnSeconds - .01, (_, _) => []);
        Check.True(!world.Npcs.Any(n => n.Line == 1 && n.Spawn!.Source == target.Spawn!.Source && n.Alive));
        world.Tick(10 + target.RespawnSeconds, (_, _) => []);
        var spawned = world.Npcs.Single(n => n.Line == 1 && n.Spawn!.Source == target.Spawn!.Source && n.Alive);
        Check.Equal(target.Actor.Generation + 1, spawned.Actor.Generation);
        Check.True(spawned.ObjectId != target.ObjectId);
    }
}
