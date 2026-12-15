namespace Server;

public static class RectangleNavigation
{
    public static NpcFreeNavigation Decode(byte[] tree, byte[] sites, byte[] heights)
    {
        if (SiteList.Decode(sites).Trailer is not int depth || depth is < 0 or > 31)
            throw new InvalidDataException("unresolved_space_extent");
        return new(RectangleTree.Decode(tree), depth, TerrainHeight.Decode(heights).Height);
    }

    public static NpcFreeNavigation Load(string areaDirectory)
    {
        var root = Path.GetFullPath(areaDirectory);
        byte[] Read(string name) => File.ReadAllBytes(ResourceCatalog.MemberPath(root, name));
        return Decode(Read("recttree.drt"), Read("sitelist.txt"), Read("height.float"));
    }
}
