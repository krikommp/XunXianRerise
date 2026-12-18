using System.Reflection;
using System.Runtime.Loader;
using System.Security.Cryptography;
using XunXian.Gameplay.Skills;

namespace XunXian.Scripting.Modules;

public sealed record ModulePublication(bool Applied, string[] Changed, string? Error = null);

public sealed class ModuleLease : IDisposable
{
    private Action? release;
    private IWorldModule? module;
    public IWorldModule Module => module ?? throw new ObjectDisposedException(nameof(ModuleLease));
    public WorldModuleManifest Manifest { get; }

    internal ModuleLease(IWorldModule module, WorldModuleManifest manifest, Action release)
    {
        this.module = module;
        this.release = release;
        Manifest = manifest;
    }

    public void Dispose()
    {
        module = null;
        Interlocked.Exchange(ref release, null)?.Invoke();
    }
}

public sealed class WorldModules : IDisposable
{
    private sealed class ModuleContext(string path, IReadOnlyDictionary<string, Assembly> shared)
        : AssemblyLoadContext(isCollectible: true)
    {
        private readonly AssemblyDependencyResolver resolver = new(path);

        protected override Assembly? Load(AssemblyName name)
        {
            if (name.Name != null && shared.TryGetValue(name.Name, out var contract)) return contract;
            string? dependency = resolver.ResolveAssemblyToPath(name);
            if (dependency == null && name.Name != null)
            {
                string sibling = Path.Combine(Path.GetDirectoryName(path)!, name.Name + ".dll");
                if (File.Exists(sibling)) dependency = sibling;
            }
            return dependency == null ? null : LoadFromAssemblyPath(dependency);
        }

        protected override IntPtr LoadUnmanagedDll(string name)
        {
            string? path = resolver.ResolveUnmanagedDllToPath(name);
            return path == null ? IntPtr.Zero : LoadUnmanagedDllFromPath(path);
        }
    }

    private sealed record Loaded(ModuleContext Context, IWorldModule Module, WorldModuleManifest Manifest)
    {
        public void Release()
        {
            try { Module.Dispose(); }
            finally { Context.Unload(); }
        }
    }

    private sealed class Artifact(string file, string hash, WorldModuleManifest manifest, Loaded loaded)
    {
        public string File { get; } = file;
        public string Hash { get; } = hash;
        public WorldModuleManifest Manifest { get; } = manifest;
        public Loaded? Loaded = loaded;
        public WeakReference? Unloaded;
        public int Pins;
    }

    private readonly Dictionary<(string Id, Version Version), Artifact> versions = [];
    private readonly Dictionary<string, Artifact> current = new(StringComparer.Ordinal);
    private readonly Dictionary<string, Artifact> pending = new(StringComparer.Ordinal);
    private readonly IReadOnlyDictionary<string, Assembly> shared;
    private readonly object gate = new();
    private DirectoryInfo? artifacts;
    private bool disposed;

    public WorldModules(IEnumerable<Assembly>? sharedContracts = null)
    {
        shared = (sharedContracts ?? []).Append(typeof(IWorldModule).Assembly).Append(typeof(CompiledSkill).Assembly).Distinct()
            .ToDictionary(assembly => assembly.GetName().Name!, StringComparer.OrdinalIgnoreCase);
    }

    public WorldModuleManifest Stage(string path)
    {
        lock (gate)
        {
            ObjectDisposedException.ThrowIf(disposed, this);
            path = Path.GetFullPath(path);
            if (!path.EndsWith(".dll", StringComparison.OrdinalIgnoreCase) || !File.Exists(path))
                throw new FileNotFoundException("module DLL not found", path);
            artifacts ??= Directory.CreateTempSubdirectory("xx-world-modules-");
            var directory = artifacts.CreateSubdirectory(Guid.NewGuid().ToString("N"));
            string copy = Path.Combine(directory.FullName, Path.GetFileName(path));
            Loaded? loaded = null;
            try
            {
                string source = Path.GetDirectoryName(path)!;
                using var digest = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
                foreach (string file in Directory.EnumerateFiles(source).Where(IsModuleArtifact).Order(StringComparer.Ordinal))
                {
                    var data = File.ReadAllBytes(file);
                    string name = Path.GetFileName(file);
                    File.WriteAllBytes(Path.Combine(directory.FullName, name), data);
                    digest.AppendData(System.Text.Encoding.UTF8.GetBytes(name));
                    digest.AppendData([0]);
                    digest.AppendData(SHA256.HashData(data));
                }
                string hash = Convert.ToHexString(digest.GetHashAndReset());
                loaded = Load(copy);
                var manifest = loaded.Manifest;
                var key = (manifest.Id, manifest.Version);
                if (versions.TryGetValue(key, out var saved))
                {
                    if (saved.Hash != hash) throw new InvalidDataException($"module version already exists: {manifest.Id} {manifest.Version}");
                    Queue(saved);
                    return saved.Manifest;
                }
                var artifact = new Artifact(copy, hash, manifest, loaded);
                versions.Add(key, artifact);
                loaded = null;
                Queue(artifact);
                return manifest;
            }
            finally
            {
                try { loaded?.Release(); }
                finally
                {
                    if (!versions.Values.Any(item => item.File == copy))
                    {
                        try { directory.Delete(recursive: true); }
                        catch (IOException) { }
                        catch (UnauthorizedAccessException) { }
                    }
                }
            }
        }
    }

    private static bool IsModuleArtifact(string path) =>
        path.EndsWith(".dll", StringComparison.OrdinalIgnoreCase) || path.EndsWith(".deps.json", StringComparison.OrdinalIgnoreCase);

    private Loaded Load(string path)
    {
        var context = new ModuleContext(path, shared);
        IWorldModule? module = null;
        try
        {
            using var assembly = File.OpenRead(path);
            var types = context.LoadFromStream(assembly).GetTypes()
                .Where(t => t.IsPublic && !t.IsAbstract && typeof(IWorldModule).IsAssignableFrom(t)).ToArray();
            if (types.Length != 1 || types[0].GetConstructor(Type.EmptyTypes) == null)
                throw new InvalidDataException("a module DLL requires one public entry point with a parameterless constructor");
            module = (IWorldModule)Activator.CreateInstance(types[0])!;
            var manifest = Freeze(module.Manifest);
            bool skillV2 = manifest is { Domain: ModuleDomain.Skill, ContractVersion: 2 };
            if (skillV2 && module is not ISkillModuleV2)
                throw new InvalidDataException("skill module contract version 2 requires ISkillModuleV2");
            module.Validate();
            if (skillV2 && ((ISkillModuleV2)module).Skills is null)
                throw new InvalidDataException("ISkillModuleV2.Skills must not be null");
            return new(context, module, manifest);
        }
        catch
        {
            try { module?.Dispose(); }
            finally { context.Unload(); }
            throw;
        }
    }

    private static WorldModuleManifest Freeze(WorldModuleManifest manifest)
    {
        if (manifest == null || string.IsNullOrWhiteSpace(manifest.Id) || manifest.Version == null ||
            !Enum.IsDefined(manifest.Domain) || manifest.StateSchema <= 0 ||
            (manifest.ContractVersion != 1 && manifest is not { Domain: ModuleDomain.Skill, ContractVersion: 2 }))
            throw new InvalidDataException("invalid or unsupported module contract");
        var dependencies = (manifest.Dependencies ?? []).ToArray();
        if (dependencies.Any(dependency => string.IsNullOrWhiteSpace(dependency.Id) || dependency.Id == manifest.Id ||
                dependency.Version == null) || dependencies.Select(d => d.Id).Distinct(StringComparer.Ordinal).Count() != dependencies.Length)
            throw new InvalidDataException("invalid module dependencies");
        return manifest with { Dependencies = dependencies };
    }

    public bool RequestRollback(string id, Version version)
    {
        lock (gate)
        {
            ObjectDisposedException.ThrowIf(disposed, this);
            if (!versions.TryGetValue((id, version), out var previous)) return false;
            Queue(previous);
            return true;
        }
    }

    private void Queue(Artifact artifact)
    {
        string id = artifact.Manifest.Id;
        var superseded = pending.GetValueOrDefault(id);
        artifact.Loaded ??= Load(artifact.File);
        pending[id] = artifact;
        if (superseded != null && superseded != artifact) TryRelease(superseded);
    }

    public ModulePublication Publish()
    {
        lock (gate)
        {
            if (disposed || pending.Count == 0) return new(false, []);
            var candidate = new Dictionary<string, Artifact>(current, StringComparer.Ordinal);
            foreach (var (id, artifact) in pending) candidate[id] = artifact;
            string? rejection = Validate(candidate);
            var queued = pending.Values.ToArray();
            pending.Clear();
            if (rejection != null)
            {
                foreach (var artifact in queued) TryRelease(artifact);
                return new(false, [], rejection);
            }
            var old = current.Values.ToArray();
            var changed = candidate.Where(pair => current.GetValueOrDefault(pair.Key) != pair.Value).Select(pair => pair.Key).ToArray();
            current.Clear();
            foreach (var (id, artifact) in candidate) current.Add(id, artifact);
            foreach (var artifact in old) TryRelease(artifact);
            return new(changed.Length != 0, changed);
        }
    }

    private string? Validate(Dictionary<string, Artifact> candidate)
    {
        foreach (var (id, artifact) in candidate)
        {
            var manifest = artifact.Manifest;
            if (current.TryGetValue(id, out var previous) && (previous.Manifest.Domain != manifest.Domain ||
                manifest.Domain == ModuleDomain.Quest && previous.Manifest.StateSchema != manifest.StateSchema))
                return $"incompatible module state: {id}";
            foreach (var dependency in manifest.Dependencies!)
                if (!candidate.TryGetValue(dependency.Id, out var required) || required.Manifest.Version != dependency.Version)
                    return $"module {id} requires {dependency.Id} {dependency.Version}";
        }
        return null;
    }

    public ModuleLease? Acquire(string id)
    {
        lock (gate)
        {
            if (disposed || !current.TryGetValue(id, out var artifact) || artifact.Loaded == null) return null;
            artifact.Pins++;
            return new(artifact.Loaded.Module, Freeze(artifact.Manifest), () =>
            {
                lock (gate)
                {
                    artifact.Pins--;
                    TryRelease(artifact);
                    CleanArtifacts();
                }
            });
        }
    }

    internal WeakReference? ReleasedContext(string id, Version version)
    {
        lock (gate) return versions.GetValueOrDefault((id, version))?.Unloaded;
    }

    private void TryRelease(Artifact artifact)
    {
        if (artifact.Pins != 0 || current.ContainsValue(artifact) || pending.ContainsValue(artifact) || artifact.Loaded is not { } loaded)
            return;
        artifact.Unloaded = new(loaded.Context);
        artifact.Loaded = null;
        try { loaded.Release(); }
        catch (Exception error) { Console.Error.WriteLine($"Module {artifact.Manifest.Id} cleanup failed: {error.Message}"); }
    }

    private void CleanArtifacts()
    {
        if (!disposed || artifacts == null || versions.Values.Any(artifact => artifact.Pins != 0)) return;
        try { artifacts.Delete(recursive: true); }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        artifacts = null;
    }

    public void Dispose()
    {
        lock (gate)
        {
            if (disposed) return;
            disposed = true;
            current.Clear();
            pending.Clear();
            foreach (var artifact in versions.Values) TryRelease(artifact);
            CleanArtifacts();
        }
    }
}
