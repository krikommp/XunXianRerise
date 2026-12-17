using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace XunXian.Runtime.Scenes;

public readonly record struct LineKey(int Faction, int Line);
public sealed record WorldLine(byte WireIndex, LineKey Key, string Name, int? EntryPort = null, ushort[]? Maps = null);
public sealed record TravelRule(int Id, byte SourceLine, ushort SourceMap, Vec3F Entrance, float Radius,
    byte TargetLine, ushort TargetMap, Vec3F Landing);

public sealed class WorldLines
{
    private readonly Dictionary<byte, WorldLine> lines;
    private readonly Dictionary<int, TravelRule> travel;

    public byte Default { get; }
    public IEnumerable<WorldLine> All => lines.Values;

    public WorldLines(IEnumerable<WorldLine> lines, byte defaultLine, IEnumerable<TravelRule>? travel = null)
    {
        this.lines = lines.ToDictionary(l => l.WireIndex);
        this.travel = (travel ?? []).ToDictionary(rule => rule.Id);
        if (!this.lines.ContainsKey(defaultLine) || this.lines.Values.Select(l => l.Key).Distinct().Count() != this.lines.Count ||
            this.lines.Values.Any(l => l.WireIndex is 0 or >= 0x1E || l.Key.Line <= 0 || l.Key.Faction <= 0 ||
                string.IsNullOrWhiteSpace(l.Name) || (l.EntryPort is int port && (port is < 1 or > 65535 || port % 4 != 0))) ||
            this.lines.Values.Where(l => l.EntryPort != null).GroupBy(l => l.EntryPort).Any(g => g.Count() > 1))
            throw new InvalidDataException("invalid world line configuration");
        if (this.travel.Values.Any(rule => rule.Id <= 0 || !float.IsFinite(rule.Radius) || rule.Radius <= 0 ||
            !Finite(rule.Entrance) || !Finite(rule.Landing) || !Allows(rule.SourceLine, rule.SourceMap) ||
            !Allows(rule.TargetLine, rule.TargetMap)))
            throw new InvalidDataException("invalid world travel configuration");
        Default = defaultLine;
    }

    private static bool Finite(Vec3F point) => float.IsFinite(point.X) && float.IsFinite(point.Y) && float.IsFinite(point.Z);

    public bool Allows(byte line, ushort map) => map > 0 && lines.TryGetValue(line, out var definition) &&
        (definition.Maps == null || definition.Maps.Contains(map));

    public LineKey? Key(byte line) => lines.GetValueOrDefault(line)?.Key;
    public string? Name(byte line) => lines.GetValueOrDefault(line)?.Name;

    internal TravelRule? Route(int id) => travel.GetValueOrDefault(id);
}
