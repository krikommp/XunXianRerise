using System.Security.Cryptography;
using System.Text.Json;
using XunXian.Scripting.Modules;

namespace Server;

internal sealed class ModuleReleaseFile(string path, ModuleAdministration admin)
{
    private sealed record Release(string? Dll = null, string? Id = null, string? Version = null);
    private byte[]? observed;
    private readonly string source = Path.GetFullPath(path);
    private static readonly JsonSerializerOptions Json = new() { PropertyNameCaseInsensitive = true };
    internal const string Actor = "local release file";

    public void Check()
    {
        if (!File.Exists(source)) return;
        byte[] data = File.ReadAllBytes(source);
        byte[] digest = SHA256.HashData(data);
        if (observed?.SequenceEqual(digest) == true) return;
        observed = digest;
        var command = JsonSerializer.Deserialize<Release>(data, Json) ?? throw new InvalidDataException("empty module release");
        if (command is { Dll: { Length: > 0 } assembly, Id: null, Version: null })
            admin.Stage(Actor, Path.GetFullPath(assembly, Path.GetDirectoryName(source)!));
        else if (command is { Dll: null, Id: { Length: > 0 } id, Version: { } version } && Version.TryParse(version, out var target))
        {
            if (!admin.Rollback(Actor, id, target)) throw new InvalidDataException("unknown rollback module version");
        }
        else throw new InvalidDataException("expected one DLL release or module id and rollback version");
    }

    public async Task WatchAsync(CancellationToken cancellation)
    {
        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(1));
        do
        {
            try { Check(); }
            catch (Exception error)
            {
                Console.Error.WriteLine($"Module release rejected: {error.Message}");
            }
        }
        while (await timer.WaitForNextTickAsync(cancellation));
    }
}
