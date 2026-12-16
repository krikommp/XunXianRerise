using System.Diagnostics;
using System.Threading.Channels;

namespace XunXian.Scripting.Modules;

public sealed record ModuleBuild(bool Succeeded, WorldModuleManifest? Manifest, string Output);

public static class ModuleDevelopment
{
    public static async Task<ModuleBuild> BuildAsync(WorldModules modules, string project, CancellationToken cancellation = default)
    {
        project = Path.GetFullPath(project);
        var outputDirectory = Directory.CreateTempSubdirectory("xx-module-build-");
        try
        {
            using var process = new Process { StartInfo = new("dotnet")
            {
                WorkingDirectory = Path.GetDirectoryName(project)!,
                UseShellExecute = false, RedirectStandardOutput = true, RedirectStandardError = true, CreateNoWindow = true
            } };
            foreach (string argument in new[] { "build", project, "--configuration", "Release", "--nologo",
                "--output", outputDirectory.FullName, "-target:Build", "--getProperty:TargetFileName" })
                process.StartInfo.ArgumentList.Add(argument);
            process.Start();
            var stdout = process.StandardOutput.ReadToEndAsync(cancellation);
            var stderr = process.StandardError.ReadToEndAsync(cancellation);
            try { await process.WaitForExitAsync(cancellation); }
            catch (OperationCanceledException)
            {
                if (!process.HasExited) process.Kill(entireProcessTree: true);
                await process.WaitForExitAsync();
                throw;
            }
            string text = await stdout;
            string diagnostics = (text + Environment.NewLine + await stderr).Trim();
            if (process.ExitCode != 0) return new(false, null, diagnostics);
            string? name = text.Split('\n', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries)
                .LastOrDefault(line => line.EndsWith(".dll", StringComparison.OrdinalIgnoreCase));
            if (name == null || Path.GetFileName(name) != name) return new(false, null, $"could not resolve module output\n{diagnostics}");
            try { return new(true, modules.Stage(Path.Combine(outputDirectory.FullName, name)), diagnostics); }
            catch (Exception error) { return new(false, null, $"{diagnostics}\n{error.Message}"); }
        }
        finally
        {
            try { outputDirectory.Delete(recursive: true); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    public static async Task WatchAsync(WorldModules modules, string project, Action<ModuleBuild> report,
        CancellationToken cancellation = default)
    {
        string root = Path.GetDirectoryName(Path.GetFullPath(project))!;
        var triggers = Channel.CreateBounded<bool>(new BoundedChannelOptions(1) { FullMode = BoundedChannelFullMode.DropWrite });
        using var watcher = new FileSystemWatcher(root) { IncludeSubdirectories = true, EnableRaisingEvents = true };
        void Changed(object? sender, FileSystemEventArgs entry)
        {
            string extension = Path.GetExtension(entry.FullPath);
            if (extension is not (".cs" or ".csproj" or ".props" or ".targets")) return;
            string relative = Path.GetRelativePath(root, entry.FullPath);
            if (relative.Split(Path.DirectorySeparatorChar).Any(component => component is "bin" or "obj" or ".git")) return;
            triggers.Writer.TryWrite(true);
        }
        watcher.Changed += Changed;
        watcher.Created += Changed;
        watcher.Deleted += Changed;
        watcher.Renamed += Changed;
        watcher.Error += (_, args) => report(new(false, null, args.GetException().Message));
        triggers.Writer.TryWrite(true);
        await foreach (var trigger in triggers.Reader.ReadAllAsync(cancellation))
        {
            await Task.Delay(250, cancellation);
            while (triggers.Reader.TryRead(out _)) { }
            report(await BuildAsync(modules, project, cancellation));
        }
    }
}
