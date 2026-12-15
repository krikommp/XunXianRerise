using System.Globalization;
using System.Reflection;

namespace Server;

[AttributeUsage(AttributeTargets.Method)]
public sealed class TestAttribute : Attribute
{
    public string? RequiresEnvironment { get; init; }
}

public static class Check
{
    public static string ResourceRoot => Environment.GetEnvironmentVariable("XX_TEST_RESOURCE_ROOT")
        ?? Path.Combine(AppContext.BaseDirectory, "fixtures");

    public static void Equal<T>(T expected, T actual, string? context = null)
    {
        if (!EqualityComparer<T>.Default.Equals(expected, actual))
            throw new Exception($"{context} expected [{expected}], got [{actual}]");
    }

    public static void True(bool condition, string? context = null)
    {
        if (!condition) throw new Exception(context ?? "Assertion failed");
    }
}

static class Runner
{
    static int Main(string[] args)
    {
        CultureInfo.DefaultThreadCurrentCulture = CultureInfo.InvariantCulture;
        foreach (var name in new[] { "XX_ENTRY_TABLE", "XX_RESOURCE_ROOT", "XX_WASHI_FEE" })
            Environment.SetEnvironmentVariable(name, null);
        var tests = Assembly.GetExecutingAssembly().GetTypes().SelectMany(t => t.GetMethods(BindingFlags.Static | BindingFlags.Public | BindingFlags.NonPublic))
            .Where(m => m.IsDefined(typeof(TestAttribute))).OrderBy(m => m.Name);
        int passed = 0, failed = 0, skipped = 0;
        foreach (var method in tests)
        {
            var name = $"{method.DeclaringType!.Name}.{method.Name}";
            if (args.Length != 0 && !args.Any(arg => name.Contains(arg, StringComparison.OrdinalIgnoreCase))) continue;
            var required = method.GetCustomAttribute<TestAttribute>()!.RequiresEnvironment;
            if (required != null && string.IsNullOrWhiteSpace(Environment.GetEnvironmentVariable(required)))
            {
                Console.WriteLine($"SKIP {name} (requires {required})");
                skipped++;
                continue;
            }
            try
            {
                if (method.Invoke(null, null) is Task task) task.GetAwaiter().GetResult();
                Console.WriteLine($"PASS {name}");
                passed++;
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine($"FAIL {name} {ex.InnerException ?? ex}");
                failed++;
            }
        }
        Console.WriteLine($"{passed} passed, {failed} failed, {skipped} skipped");
        return failed == 0 && passed > 0 ? 0 : 1;
    }
}
