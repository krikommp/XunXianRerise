using System.Text;
namespace Server;

public static class DnmDoors
{
    static readonly Encoding Labels = CodePagesEncodingProvider.Instance.GetEncoding(54936,
        EncoderFallback.ExceptionFallback,DecoderFallback.ExceptionFallback)!;

    public static DoorMesh Bind(string id, DnmMesh mesh, SiteList sites)
    {
        static string? Label(byte[] raw)
        {
            try { return Labels.GetString(raw); }
            catch (DecoderFallbackException) { return null; }
        }
        return new(id,
            mesh.Faces.Select(f=>new uint[]{(uint)f.A,(uint)f.B,(uint)f.C}).ToArray(),
            mesh.Neighbors.Select(n=>new uint[]{unchecked((uint)n.A),unchecked((uint)n.B),unchecked((uint)n.C)}).ToArray(),
            mesh.Doors.Select(d=>new DoorDefinition(Label(d.Label),unchecked((int)d.First),unchecked((int)d.Second))).ToArray(),
            sites.DoorPrefixes.TryGetValue(id,out var prefixes) ? prefixes.ToArray() : []);
    }
}
