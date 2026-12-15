using System;
using System.IO;

namespace Server;

public static class Replay
{
    public static int Run(string[] args)
    {
        if (args.Length != 2)
        {
            Console.Error.WriteLine("usage: scene80-replay <initial|resume> <scratch-journal>");
            return 1;
        }
        if (args[0] is not ("initial" or "resume"))
        {
            Console.Error.WriteLine("phase must be initial or resume");
            return 1;
        }

        try
        {
            using var scene = new World(args[1]);
            if (args[0] == "initial") Initial(scene);
            else Resume(scene);
            return 0;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or ArgumentException or InvalidOperationException)
        {
            Console.Error.WriteLine(error.Message);
            return 1;
        }
    }

    private static void Expect(World scene, string command, string expected)
    {
        string actual = scene.Execute(command);
        if (actual != expected)
            throw new InvalidOperationException($"{command}: expected '{expected}', got '{actual}'");
    }

    private static void Initial(World scene)
    {
        Expect(scene, "create-basic 1 11 0 0", "OK");
        Expect(scene, "create-basic 2 12 0 0", "OK");
        Expect(scene, "enter 1 11 0", "OK 1");
        Expect(scene, "enter 2 12 0", "OK 1");
        Expect(scene, "snapshot 1 1", "OK 0 0 0");
        Expect(scene, "snapshot 2 1", "OK 0 0 0");
        Expect(scene, "move 1 1 0 1 12 -8", "OK 1 12 -8");

        // The old connection's deferred leave arrives after its replacement.
        Expect(scene, "enter 1 11 1", "OK 2");
        Expect(scene, "snapshot 1 2", "OK 1 12 -8");
        Expect(scene, "move 1 2 1 2 15 -6", "OK 2 15 -6");
        Expect(scene, "move 2 1 0 1 -2 20", "OK 1 -2 20");
        Expect(scene, "leave 1 1", "ERR world:StaleSession");
        Expect(scene, "move 1 1 2 3 0 0", "ERR world:StaleSession");
        Expect(scene, "snapshot 1 2", "OK 2 15 -6");
        Expect(scene, "snapshot 2 1", "OK 1 -2 20");
        Expect(scene, "move 1 2 1 2 15 -6", "OK 2 15 -6");
        Expect(scene, "leave 1 2", "OK");
        Expect(scene, "snapshot 1 2", "ERR world:StaleSession");
        Expect(scene, "snapshot 2 1", "OK 1 -2 20");
        Console.WriteLine("scene=80 takeover=ok late_leave=rejected a_revision=2 b_revision=1");
    }

    private static void Resume(World scene)
    {
        Expect(scene, "snapshot 1 2", "ERR world:StaleSession");
        Expect(scene, "snapshot 2 1", "ERR world:StaleSession");
        Expect(scene, "enter 1 11 1", "ERR world:GenerationConflict");
        Expect(scene, "enter 1 11 2", "OK 3");
        Expect(scene, "enter 2 12 1", "OK 2");
        Expect(scene, "snapshot 1 3", "OK 2 15 -6");
        Expect(scene, "snapshot 2 2", "OK 1 -2 20");
        Expect(scene, "move 1 3 1 2 15 -6", "OK 2 15 -6");
        Expect(scene, "snapshot 1 3", "OK 2 15 -6");
        Console.WriteLine("scene=80 recovery=ok replay=deduplicated a_generation=3 b_generation=2");
    }
}
