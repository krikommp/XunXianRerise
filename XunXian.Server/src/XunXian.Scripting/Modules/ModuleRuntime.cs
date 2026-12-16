namespace XunXian.Scripting.Modules;

public sealed record ModuleOutput(string Module, Version Version, long Instance, ushort Scene, byte? Line, ModuleTick Result);

public sealed class ModuleRuntime(WorldModules modules) : IDisposable
{
    private sealed record Active(ModuleLease Lease, ModuleInvocation Invocation, IModuleExecution Execution)
    {
        public void Dispose()
        {
            try { Execution.Dispose(); }
            finally { Lease.Dispose(); }
        }
    }

    private readonly Dictionary<(string Module, long Instance), Active> active = [];

    public bool Start(string id, ModuleInvocation invocation)
    {
        var key = (id, invocation.InstanceId);
        if (active.ContainsKey(key)) return false;
        var lease = modules.Acquire(id);
        if (lease == null) return false;
        try
        {
            var run = lease.Module.Start(invocation) ?? throw new InvalidDataException("module returned no execution");
            active.Add(key, new(lease, invocation, run));
            return true;
        }
        catch
        {
            lease.Dispose();
            throw;
        }
    }

    public IReadOnlyList<ModuleOutput> Advance(long frame)
    {
        var output = new List<ModuleOutput>();
        foreach (var (key, entry) in active.OrderBy(pair => pair.Key.Module, StringComparer.Ordinal)
            .ThenBy(pair => pair.Key.Instance).ToArray())
        {
            try
            {
                var result = entry.Execution.Advance(frame);
                output.Add(new(key.Module, entry.Lease.Manifest.Version, key.Instance, entry.Invocation.Scene, entry.Invocation.Line, result));
                if (result.Finished) Stop(key.Module, key.Instance);
            }
            catch (Exception error)
            {
                Console.Error.WriteLine($"Module {key.Module} instance {key.Instance}: {error.Message}");
                Stop(key.Module, key.Instance);
            }
        }
        return output;
    }

    public bool Stop(string id, long instance)
    {
        if (!active.Remove((id, instance), out var entry)) return false;
        try { entry.Dispose(); }
        catch (Exception error) { Console.Error.WriteLine($"Module {id} instance {instance} cleanup: {error.Message}"); }
        return true;
    }

    public void Dispose()
    {
        foreach (var (id, instance) in active.Keys.ToArray()) Stop(id, instance);
    }
}

public enum ModuleAdminAction { Stage, Rollback }
public sealed record ModuleAudit(string Actor, ModuleAdminAction Action, string Target, bool Accepted, DateTimeOffset Utc);

public sealed class ModuleAdministration(
    WorldModules modules, Func<string, ModuleAdminAction, bool> authorize, Action<ModuleAudit> audit)
{
    public WorldModuleManifest Stage(string actor, string path) =>
        Execute(actor, ModuleAdminAction.Stage, Path.GetFileName(path), () => modules.Stage(path), _ => true);

    public bool Rollback(string actor, string module, Version version) =>
        Execute(actor, ModuleAdminAction.Rollback, $"{module}/{version}", () => modules.RequestRollback(module, version), result => result);

    private T Execute<T>(string actor, ModuleAdminAction action, string target, Func<T> apply, Func<T, bool> accepted)
    {
        bool applied = false;
        try
        {
            if (!authorize(actor, action)) throw new UnauthorizedAccessException("module administrator access required");
            T result = apply();
            applied = accepted(result);
            return result;
        }
        finally { audit(new(actor, action, target, applied, DateTimeOffset.UtcNow)); }
    }
}
