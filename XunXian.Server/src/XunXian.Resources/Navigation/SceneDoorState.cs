namespace Server;

// Decoded DNM triangles and site-list prefixes. A null label failed decoding.
public sealed record DoorDefinition(string? Label, int First, int Second);
public sealed record DoorMesh(string MeshId, IReadOnlyList<uint[]> Faces, IReadOnlyList<uint[]> Neighbors,
    IReadOnlyList<DoorDefinition> Doors, IReadOnlyList<string> Prefixes);
public readonly record struct DoorSlot(int Face, int Slot, uint Target);
public sealed record DoorSnapshot(string MeshId, string Name, bool Open, DoorSlot[] Slots, uint[][] FaceNeighbors);

/// <summary>One instance per scene. The loaded meshes can be shared across instances.</summary>
public sealed class SceneDoorState(IEnumerable<DoorMesh> loadedMeshes)
{
    public const uint EmptyNeighbor = uint.MaxValue;
    private readonly Dictionary<string, DoorMesh> meshes = loadedMeshes.ToDictionary(m => m.MeshId, StringComparer.Ordinal);
    private readonly Dictionary<string, uint[][]> neighbors = new(StringComparer.Ordinal);

    public DoorMesh MeshWithCurrentNeighbors(string meshId)
    {
        if (string.IsNullOrEmpty(meshId) || !meshId.All(char.IsAsciiHexDigit))
            throw new ArgumentException("Expected a hexadecimal scene mesh identifier", nameof(meshId));
        if (!meshes.TryGetValue(meshId, out var mesh))
            throw new KeyNotFoundException($"Mesh '{meshId}' is not loaded");
        return neighbors.TryGetValue(meshId, out var rows) ? mesh with { Neighbors = rows } : mesh;
    }

    private static IEnumerable<DoorDefinition> Matches(DoorMesh mesh, string name)
    {
        foreach (var door in mesh.Doors)
        {
            if (door.Label is null) continue;
            string label = door.Label.Split('\0', 2)[0];
            if (mesh.Prefixes.Any(prefix => prefix + label == name)) yield return door;
        }
    }

    public DoorSnapshot DoorByName(string name, bool? closed = null)
    {
        var matches = meshes.Values.Where(mesh => Matches(mesh, name).Any()).Take(2).ToArray();
        if (matches.Length != 1) throw new KeyNotFoundException("Door name must identify one loaded mesh");
        return Door(matches[0].MeshId, name, closed);
    }

    public DoorSnapshot Door(string meshId, string name, bool? closed = null)
    {
        var mesh = MeshWithCurrentNeighbors(meshId);
        var matches = Matches(mesh, name).Take(2).ToArray();
        if (matches.Length == 0) throw new KeyNotFoundException("Door is not loaded for this mesh");
        const string invalid = "Door does not identify one valid shared edge";
        var (_, first, second) = matches[0];
        if (matches.Length != 1 || (uint)first >= mesh.Faces.Count || (uint)second >= mesh.Faces.Count)
            throw new InvalidOperationException(invalid);

        // Derive both slots from vertices, even when the archived links are absent or asymmetric.
        var shared = mesh.Faces[first].Intersect(mesh.Faces[second]).ToArray();
        if (shared.Length != 2) throw new InvalidOperationException(invalid);
        int EdgeSlot(uint[] face)
        {
            for (int i = 0; i < 3; i++)
            {
                uint start = face[i], end = face[(i + 1) % 3];
                if ((start == shared[0] && end == shared[1]) || (start == shared[1] && end == shared[0])) return i;
            }
            throw new InvalidOperationException(invalid);
        }

        int left = EdgeSlot(mesh.Faces[first]), right = EdgeSlot(mesh.Faces[second]);
        uint[] a = mesh.Neighbors[first].ToArray(), b = mesh.Neighbors[second].ToArray();
        if (closed is bool close)
        {
            a[left] = close ? EmptyNeighbor : (uint)second;
            b[right] = close ? EmptyNeighbor : (uint)first;
            if (!neighbors.TryGetValue(meshId, out var rows))
                neighbors.Add(meshId, rows = mesh.Neighbors.ToArray());
            rows[first] = a.ToArray();
            rows[second] = b.ToArray();
        }
        return new(meshId, name, a[left] == second && b[right] == first,
            [new(first, left, a[left]), new(second, right, b[right])], [a, b]);
    }
}
