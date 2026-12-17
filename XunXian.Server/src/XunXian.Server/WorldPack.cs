using System.Security.Cryptography;
using System.Text.Json;
using XunXian.Resources.Tables;
using XunXian.Runtime.Inventory;

namespace Server;

internal sealed record PackMember(string Path, string Sha256, int Bytes, string Source, string Origin);
internal sealed record PackManifest(int Format, ushort Scene, PackMember[] Members, string[] MissingRefresh);

internal static class WorldPack
{
    public static PackManifest Export(string mainSource, string scenesRoot, ushort scene, string output)
    {
        var catalog = ResourceCatalog.Read(mainSource);
        var tables = catalog.OpenTableManager(GatewayApplication.OnlineTableIds);
        var maps = new WorldMaps(catalog, tables, scenesRoot);
        var map = maps.Load(scene);
        string relative = maps.SourceDirectory(scene);
        var required = new SortedSet<string>(StringComparer.Ordinal) { TableReader.IndexFile };
        var registrations = TableCatalog.Read(catalog.ReadBlob);
        foreach (int table in GatewayApplication.OnlineTableIds.Concat([23, 49, 56, 57, 137]).Distinct())
            foreach (string member in registrations.Registrations[table].Paths)
                required.Add(member);
        var availableMembers = catalog.Names().ToHashSet(StringComparer.Ordinal);
        foreach (int table in ItemUseRuntime.TableIds)
            if (registrations.Registrations.TryGetValue(table, out var registration))
                foreach (string member in registration.Paths)
                    if (availableMembers.Contains(member)) required.Add(member);
        var missing = new List<string>();
        foreach (int area in map.Areas.Distinct())
        foreach (bool still in new[] { false, true })
        {
            var (status, member) = AreaRefreshTable.Source(catalog, area, still);
            if (status == "ok" && member != null) required.Add(member);
            else missing.Add($"area {area} {member ?? (still ? "still" : "npc")}: {status}");
        }

        string target = Path.GetFullPath(output);
        if (Directory.Exists(target) || File.Exists(target)) throw new IOException("world pack destination already exists");
        string staging = target + "." + Guid.NewGuid().ToString("N");
        Directory.CreateDirectory(staging);
        try
        {
            var files = new List<PackMember>();
            void Write(string path, byte[] data, string source, string origin)
            {
                string file = Path.Combine(staging, TableReader.ResourcePath(path));
                Directory.CreateDirectory(Path.GetDirectoryName(file)!);
                File.WriteAllBytes(file, data);
                files.Add(new(path, Convert.ToHexStringLower(SHA256.HashData(data)), data.Length, source, origin));
            }
            foreach (string member in required)
            {
                var data = catalog.ReadBlob(member);
                Write("mb/" + member, data.Data, data.Source, data.Location);
            }
            void ReadScene(string member)
            {
                string source = ResourceCatalog.MemberPath(Path.GetFullPath(scenesRoot), relative + "/" + member);
                Write($"scn/{relative}/{member}", File.ReadAllBytes(source), "disk", source);
            }
            ReadScene("mark.xml");
            foreach (string member in new[] { "height.float", "sitelist.txt", "recttree.drt" })
                ReadScene("area/" + member);
            string siteList = ResourceCatalog.MemberPath(staging, $"scn/{relative}/area/sitelist.txt");
            foreach (string mesh in SiteList.Decode(File.ReadAllBytes(siteList)).Sites.Select(site => site.Id).Distinct(StringComparer.Ordinal))
                ReadScene($"area/{mesh}.dnm");
            var manifest = new PackManifest(1, scene, files.ToArray(), missing.ToArray());
            File.WriteAllBytes(Path.Combine(staging, "world-pack.json"), JsonSerializer.SerializeToUtf8Bytes(manifest));
            Verify(staging);
            Directory.Move(staging, target);
            return manifest;
        }
        finally
        {
            if (Directory.Exists(staging) && Path.GetDirectoryName(staging) == Path.GetDirectoryName(target))
                Directory.Delete(staging, recursive: true);
        }
    }

    public static PackManifest Verify(string root)
    {
        root = Path.GetFullPath(root);
        var manifest = JsonSerializer.Deserialize<PackManifest>(File.ReadAllBytes(ResourceCatalog.MemberPath(root, "world-pack.json")));
        if (manifest is not { Format: 1, Scene: > 0, Members.Length: > 0 } ||
            manifest.Members.Select(m => m.Path).Distinct(StringComparer.OrdinalIgnoreCase).Count() != manifest.Members.Length)
            throw new InvalidDataException("invalid world pack manifest");
        foreach (var member in manifest.Members)
        {
            string path = ResourceCatalog.MemberPath(root, member.Path);
            using var file = File.OpenRead(path);
            if (file.Length != member.Bytes || !member.Sha256.Equals(Convert.ToHexStringLower(SHA256.HashData(file)), StringComparison.Ordinal))
                throw new InvalidDataException($"world pack checksum mismatch: {member.Path}");
        }
        return manifest;
    }
}
