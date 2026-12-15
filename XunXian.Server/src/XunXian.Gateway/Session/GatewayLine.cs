namespace XunXian.Gateway.Session;

public sealed record LineServerEntry(int GzsIndex, string Name, int Load, int Status);

public sealed class GatewayLineRouter
{
    private readonly Dictionary<int, LineServerEntry> lines = [];

    public void RegisterLine(LineServerEntry entry) => lines[entry.GzsIndex] = entry;

    public LineServerEntry? GetLine(int gzsIndex) => lines.GetValueOrDefault(gzsIndex);

    public IReadOnlyList<LineServerEntry> AvailableLines =>
        lines.Values.OrderBy(l => l.GzsIndex).ToArray();
}
