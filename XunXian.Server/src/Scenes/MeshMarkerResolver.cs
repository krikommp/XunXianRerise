using Vertex = Server.DnmMesh.Vertex;
namespace Server;

public sealed class MeshMarkerResolver(NpcFreeNavigation navigation, IReadOnlyDictionary<string,DnmMesh> meshes)
{
    private readonly RectangleMarkerResolver rectangles = new(navigation);
    private const double Epsilon = 1e-4f;

    private static float Cross(Vertex a, Vertex b, double x, double z) =>
        (float)(((double)b.X-a.X)*(z-a.Z)-((double)b.Z-a.Z)*(x-a.X));

    private static float? Hit(Vertex a, Vertex b, Vertex c, double x, double y, double z)
    {
        if (x < Math.Min(a.X,Math.Min(b.X,c.X))-Epsilon || x > Math.Max(a.X,Math.Max(b.X,c.X))+Epsilon ||
            z < Math.Min(a.Z,Math.Min(b.Z,c.Z))-Epsilon || z > Math.Max(a.Z,Math.Max(b.Z,c.Z))+Epsilon ||
            Cross(a,b,x,z)>Epsilon || Cross(b,c,x,z)>Epsilon || Cross(c,a,x,z)>Epsilon) return null;
        double ux=(double)b.X-a.X, uz=(double)b.Z-a.Z, vx=(double)c.X-a.X, vz=(double)c.Z-a.Z;
        double det=ux*vz-uz*vx;
        if (det == 0) return null;
        double u=((x-a.X)*vz-(z-a.Z)*vx)/det, v=(ux*(z-a.Z)-uz*(x-a.X))/det;
        float height=(float)(a.Y+u*((double)b.Y-a.Y)+v*((double)c.Y-a.Y));
        return (float)Math.Abs(height-y)<0.5f ? height : null;
    }

    public NpcMarker? Resolve(RefreshMarker marker, bool literal)
    {
        if (literal || RectangleMarkerResolver.Yaw(marker) is not int yaw) return null;
        float x=(float)marker.X, y=(float)marker.Y, z=(float)marker.Z;
        if (!float.IsFinite(x) || !float.IsFinite(y) || !float.IsFinite(z)) return null;
        return Locate(x,y,z,yaw,out _) ?? rectangles.Resolve(marker,false);
    }

    private readonly record struct FaceHit(string Name,int Face);
    private NpcMarker? Locate(float x,float y,float z,int yaw,out FaceHit face)
    {
        face=default;
        NpcMarker? match=null;
        foreach (var (identifier,mesh) in meshes)
        for (int i=0; i<mesh.Faces.Count; i++)
        {
            var f=mesh.Faces[i];
            if (Hit(mesh.Vertices[f.A],mesh.Vertices[f.B],mesh.Vertices[f.C],x,y,z) is not float height) continue;
            if (match != null) return new(0,new(x,z),Failure:"mesh_ambiguous");
            face=new(identifier,i);
            if (NavigationBindings.SitelistMeshKey(identifier) is not uint key)
                match = new(0,new(x,z),Failure:"mesh_candidate");
            else match = new(NavigationBindings.TriangleAreaId(key,(uint)i,mesh.Links.Contains(i)),new(x,z),height,true,yaw);
        }
        return match;
    }

    public RefreshPlacement? GroundSegment(RefreshPlacement origin,NpcFreePosition point)
    {
        if (point.X is <0 or >=4096 || point.Z is <0 or >=4096 || !double.IsFinite(point.X) || !double.IsFinite(point.Z) || !double.IsFinite(origin.Height)) return null;
        var from=new NpcFreePosition((float)origin.Point.X,(float)origin.Point.Z);
        float x=(float)point.X,z=(float)point.Z,y=(float)origin.Height;
        var source=Locate((float)from.X,y,(float)from.Z,0,out var a);
        var target=Locate(x,y,z,0,out var b);
        if (source?.Failure!=null || target?.Failure!=null) return null;
        if (target?.MeshHeight is double height)
        {
            if (source==null || a.Name!=b.Name || !MeshLine.Reaches(meshes[a.Name],a.Face,b.Face,from,target.Portal)) return null;
            return new(target.Portal,target.NavigationId,height,"archive_mesh");
        }
        var end=new NpcFreePosition(x,z);
        if (source!=null || rectangles.AreaOf(from.X,from.Z) is not {} start || rectangles.AreaOf(x,z) is not {State:1} dest ||
            !RectangleTravel.Reaches(navigation.Root,start,from,end,dest.AreaId) || RefreshPlacement.Sample(navigation,end) is not double ground) return null;
        return new(end,dest.AreaId,ground,"archive_rectangle");
    }
}
