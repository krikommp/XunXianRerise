using System.Formats.Tar;
using System.IO.Compression;
using System.Security.Cryptography;
using Server;
using XunXian.Resources.Tables;

namespace XunXian.Resources.Mount;

public sealed record MountedResource(
    string Namespace,
    string Path,
    byte[] Data,
    string Source,
    string Origin,
    int? RootBlock = null,
    long? MtimeSeconds = null)
{
    public ResourceProvenance Describe() =>
        new(Path, Source, Origin, RootBlock, Data.Length,
            Convert.ToHexStringLower(SHA256.HashData(Data)));
}

/// <summary>
/// Reads files from an archived .tar.gz world snapshot or an unpacked TTYGZS directory.
/// Names are case-sensitive and relative to their namespace.
/// </summary>
public sealed class WorldResources : IDisposable
{
    public const string DefaultArchivePrefix = "home/xxserver-snapshot/payload/runtime/xx/shm/TTYGZS/";

    public static readonly IReadOnlyDictionary<string, string> LooseRoots = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        ["mb"] = "mb",
        ["dynamicmb"] = "dynamicmb",
        ["script"] = "script",
        ["scn"] = "resource/scn",
    };

    public static readonly IReadOnlyDictionary<string, string> PackRoots = new Dictionary<string, string>(StringComparer.Ordinal)
    {
        ["mb"] = "mb.dpk",
        ["script"] = "script.dpk",
        ["dynamicpack"] = "dynamicmb/mb.dpk",
    };

    public static readonly string[] AllNamespaces = ["mb", "dynamicmb", "script", "scn", "dynamicpack"];

    private readonly string root;
    private readonly string archivePrefix;
    private readonly string[] namespaces;
    private readonly Lock ioLock = new();

    private bool opened;
    private bool directoryMode;
    private string? scratchDir;
    private FileStream? spoolStream;

    private readonly Dictionary<string, Dictionary<string, string>> looseDiskPaths = new(StringComparer.Ordinal);
    private readonly Dictionary<string, Dictionary<string, (long Offset, int Length, bool Compressed, long Mtime)>> looseSpool = new(StringComparer.Ordinal);
    private readonly Dictionary<string, string> packPaths = new(StringComparer.Ordinal);
    private readonly Dictionary<string, DpkDirectory> packs = new(StringComparer.Ordinal);
    private readonly Dictionary<string, string[]> cachedNames = new(StringComparer.Ordinal);
    private readonly Dictionary<string, HashSet<string>> directoryChildrenCache = new(StringComparer.OrdinalIgnoreCase);

    public IReadOnlyList<string> Namespaces => namespaces;

    public WorldResources(string archiveOrDirectory, IEnumerable<string>? namespaces = null, string archivePrefix = DefaultArchivePrefix)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(archiveOrDirectory);
        root = Path.GetFullPath(archiveOrDirectory);
        this.archivePrefix = TableReader.ResourcePath(archivePrefix.TrimEnd('/')) + "/";

        var selected = (namespaces ?? AllNamespaces).Distinct(StringComparer.Ordinal).ToArray();
        if (selected.Length == 0 || selected.Any(ns => !AllNamespaces.Contains(ns, StringComparer.Ordinal)))
        {
            throw new ArgumentException($"invalid resource namespace selection: {string.Join(", ", selected)}", nameof(namespaces));
        }
        this.namespaces = selected;
        Open();
    }

    private void Open()
    {
        if (opened) throw new InvalidOperationException("mount is already open");
        opened = true;

        foreach (var ns in namespaces)
        {
            looseDiskPaths[ns] = new Dictionary<string, string>(StringComparer.Ordinal);
            looseSpool[ns] = new Dictionary<string, (long, int, bool, long)>(StringComparer.Ordinal);
        }

        directoryMode = Directory.Exists(root);
        try
        {
            if (directoryMode)
            {
                var top = new HashSet<string>(
                    Directory.EnumerateFileSystemEntries(root).Select(Path.GetFileName).OfType<string>(),
                    StringComparer.Ordinal);
                string[] markers = ["mb", "mb.dpk", "dynamicmb", "script", "script.dpk", "resource"];
                if (!markers.Any(top.Contains))
                {
                    throw new InvalidDataException($"directory has no world resource roots: {root}");
                }
                foreach (var ns in namespaces)
                {
                    if (PackRoots.TryGetValue(ns, out var packRel))
                    {
                        var exact = ExactDiskPath(root, packRel);
                        if (exact != null && File.Exists(exact))
                        {
                            packPaths[ns] = exact;
                        }
                    }
                }
            }
            else
            {
                ScanArchive();
            }
        }
        catch
        {
            Dispose();
            throw;
        }
    }

    private void ScanArchive()
    {
        scratchDir = Directory.CreateTempSubdirectory("world-mount-").FullName;
        var spoolPath = Path.Combine(scratchDir, "spool.bin");
        spoolStream = new FileStream(spoolPath, FileMode.CreateNew, FileAccess.ReadWrite, FileShare.None);

        var packByRel = PackRoots.ToDictionary(kv => kv.Value, kv => kv.Key, StringComparer.Ordinal);
        var loosePrefixes = namespaces
            .Where(ns => LooseRoots.ContainsKey(ns))
            .Select(ns => (Namespace: ns, Prefix: LooseRoots[ns] + "/"))
            .ToArray();

        bool sawWorld = false;
        using var fileStream = File.OpenRead(root);
        using var gzip = new GZipStream(fileStream, CompressionMode.Decompress);
        using var tar = new TarReader(gzip);

        while (tar.GetNextEntry() is TarEntry entry)
        {
            if (entry.EntryType is not (TarEntryType.RegularFile or TarEntryType.V7RegularFile))
            {
                continue;
            }
            if (!entry.Name.StartsWith(archivePrefix, StringComparison.Ordinal))
            {
                continue;
            }

            sawWorld = true;
            string relative = entry.Name[archivePrefix.Length..];

            if (packByRel.TryGetValue(relative, out var packNs))
            {
                if (namespaces.Contains(packNs, StringComparer.Ordinal))
                {
                    if (packPaths.ContainsKey(packNs))
                    {
                        throw new InvalidDataException($"duplicate pack in archive: {relative}");
                    }
                    var dpkPath = Path.Combine(scratchDir, packNs + ".dpk");
                    if (entry.DataStream != null)
                    {
                        using var dst = File.Create(dpkPath);
                        entry.DataStream.CopyTo(dst);
                    }
                    else
                    {
                        File.WriteAllBytes(dpkPath, []);
                    }
                    packPaths[packNs] = dpkPath;
                }
                continue;
            }

            foreach (var (ns, prefix) in loosePrefixes)
            {
                if (!relative.StartsWith(prefix, StringComparison.Ordinal))
                {
                    continue;
                }

                string name = TableReader.ResourcePath(relative[prefix.Length..]);
                if (looseSpool[ns].ContainsKey(name))
                {
                    throw new InvalidDataException($"duplicate loose resource: {ns}/{name}");
                }

                byte[] raw;
                if (entry.DataStream != null)
                {
                    using var ms = new MemoryStream();
                    entry.DataStream.CopyTo(ms);
                    raw = ms.ToArray();
                }
                else
                {
                    raw = [];
                }

                byte[] stored = raw;
                bool compressed = false;
                if (raw.Length >= 1024)
                {
                    using var ms = new MemoryStream();
                    using (var z = new ZLibStream(ms, CompressionLevel.Fastest, leaveOpen: true))
                    {
                        z.Write(raw, 0, raw.Length);
                    }
                    if (ms.Length < raw.Length)
                    {
                        stored = ms.ToArray();
                        compressed = true;
                    }
                }

                long offset = spoolStream.Position;
                spoolStream.Write(stored, 0, stored.Length);
                long mtime = entry.ModificationTime.ToUnixTimeSeconds();
                looseSpool[ns][name] = (offset, stored.Length, compressed, mtime);
                break;
            }
        }

        if (!sawWorld)
        {
            throw new InvalidDataException($"archive has no files under {archivePrefix}");
        }
    }

    public IReadOnlyList<string> Names(string ns)
    {
        CheckNamespace(ns);
        if (cachedNames.TryGetValue(ns, out var existing))
        {
            return existing;
        }

        var paths = new HashSet<string>(StringComparer.Ordinal);
        if (directoryMode)
        {
            foreach (var name in ScanDiskNames(ns))
            {
                paths.Add(name);
            }
        }
        else
        {
            foreach (var name in looseSpool[ns].Keys)
            {
                paths.Add(name);
            }
        }

        var dpk = GetPack(ns);
        if (dpk != null)
        {
            foreach (var name in dpk.Entries.Keys)
            {
                paths.Add(name);
            }
        }

        var sorted = paths.OrderBy(p => p, StringComparer.Ordinal).ToArray();
        cachedNames[ns] = sorted;
        return sorted;
    }

    public MountedResource Read(string ns, string relativePath)
    {
        CheckNamespace(ns);
        var path = TableReader.ResourcePath(relativePath);

        if (LooseRoots.TryGetValue(ns, out var looseRoot))
        {
            string origin = $"{looseRoot}/{path}";
            if (directoryMode && !PackRoots.Values.Contains(origin, StringComparer.Ordinal))
            {
                if (!looseDiskPaths[ns].TryGetValue(path, out var diskPath) && !cachedNames.ContainsKey(ns))
                {
                    diskPath = ExactDiskPath(root, origin);
                }
                if (diskPath != null && File.Exists(diskPath))
                {
                    byte[] data = File.ReadAllBytes(diskPath);
                    long mtime = new DateTimeOffset(File.GetLastWriteTimeUtc(diskPath)).ToUnixTimeSeconds();
                    return new MountedResource(ns, path, data, "disk", origin, MtimeSeconds: mtime);
                }
            }
            else if (!directoryMode && looseSpool[ns].TryGetValue(path, out var entry))
            {
                byte[] buffer = new byte[entry.Length];
                lock (ioLock)
                {
                    spoolStream!.Position = entry.Offset;
                    spoolStream.ReadExactly(buffer);
                }
                byte[] data = entry.Compressed ? DecompressZlib(buffer) : buffer;
                return new MountedResource(ns, path, data, "disk", origin, MtimeSeconds: entry.Mtime);
            }
        }

        return ReadPacked(ns, path);
    }

    public MountedResource ReadPacked(string ns, string relativePath)
    {
        CheckNamespace(ns);
        var path = TableReader.ResourcePath(relativePath);
        var dpk = GetPack(ns);
        if (dpk != null && dpk.Entries.TryGetValue(path, out int block))
        {
            return new MountedResource(ns, path, dpk.ReadBlock(block), "pack", $"{PackRoots[ns]}!/{path}", block);
        }
        throw new FileNotFoundException($"{ns}/{path}");
    }

    private DpkDirectory? GetPack(string ns)
    {
        if (!packPaths.TryGetValue(ns, out var dpkPath))
        {
            return null;
        }
        if (!packs.TryGetValue(ns, out var dpk))
        {
            dpk = new DpkDirectory(dpkPath);
            packs[ns] = dpk;
        }
        return dpk;
    }

    private IEnumerable<string> ScanDiskNames(string ns)
    {
        if (!LooseRoots.TryGetValue(ns, out var prefix))
        {
            yield break;
        }
        var baseDir = ExactDiskPath(root, prefix);
        if (baseDir == null)
        {
            yield break;
        }
        if (!Directory.Exists(baseDir))
        {
            throw new DirectoryNotFoundException(baseDir);
        }

        var stack = new Stack<string>();
        stack.Push(baseDir);
        while (stack.Count > 0)
        {
            var folder = stack.Pop();
            foreach (var dir in Directory.EnumerateDirectories(folder))
            {
                if (!IsLink(dir))
                {
                    stack.Push(dir);
                }
            }
            foreach (var file in Directory.EnumerateFiles(folder))
            {
                if (IsLink(file))
                {
                    continue;
                }
                var rel = Path.GetRelativePath(baseDir, file).Replace('\\', '/');
                var name = TableReader.ResourcePath(rel);
                if (!PackRoots.Values.Contains($"{prefix}/{name}", StringComparer.Ordinal))
                {
                    looseDiskPaths[ns][name] = file;
                    yield return name;
                }
            }
        }
    }

    private string? ExactDiskPath(string baseDir, string relativePosix)
    {
        var current = baseDir;
        foreach (var part in relativePosix.Split('/'))
        {
            if (!directoryChildrenCache.TryGetValue(current, out var children))
            {
                if (!Directory.Exists(current))
                {
                    return null;
                }
                children = new HashSet<string>(
                    Directory.EnumerateFileSystemEntries(current).Select(Path.GetFileName).OfType<string>(),
                    StringComparer.Ordinal);
                directoryChildrenCache[current] = children;
            }
            if (!children.Contains(part))
            {
                return null;
            }
            current = Path.Combine(current, part);
            if (IsLink(current))
            {
                return null;
            }
        }

        var resolved = Path.GetFullPath(current);
        var baseWithSep = baseDir.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
            + Path.DirectorySeparatorChar;
        if (!resolved.StartsWith(baseWithSep, StringComparison.OrdinalIgnoreCase))
        {
            throw new ArgumentException($"resource path escapes its root: '{relativePosix}'", nameof(relativePosix));
        }
        return resolved;
    }

    private static bool IsLink(string path)
    {
        var attrs = File.GetAttributes(path);
        return (attrs & FileAttributes.ReparsePoint) != 0;
    }

    private static byte[] DecompressZlib(byte[] compressed)
    {
        using var src = new MemoryStream(compressed, writable: false);
        using var zlib = new ZLibStream(src, CompressionMode.Decompress);
        using var dst = new MemoryStream();
        zlib.CopyTo(dst);
        return dst.ToArray();
    }

    private void CheckNamespace(string ns)
    {
        if (!opened) throw new ObjectDisposedException(nameof(WorldResources));
        if (!namespaces.Contains(ns, StringComparer.Ordinal))
        {
            throw new KeyNotFoundException($"resource namespace is not mounted: '{ns}'");
        }
    }

    public void Dispose()
    {
        if (!opened) return;
        opened = false;
        spoolStream?.Dispose();
        spoolStream = null;
        packs.Clear();
        packPaths.Clear();
        looseDiskPaths.Clear();
        looseSpool.Clear();
        cachedNames.Clear();
        directoryChildrenCache.Clear();
        if (scratchDir != null && Directory.Exists(scratchDir))
        {
            try { Directory.Delete(scratchDir, recursive: true); } catch { }
            scratchDir = null;
        }
    }
}
