namespace Server;

public sealed record NpcMarker(ulong NavigationId, NpcFreePosition Portal, double? MeshHeight = null, bool Mesh = false, int? PortalYaw = null, string? Failure = null);
public sealed record NpcRefreshRow(int Line, int Count, bool RandomMarkers, int[] Candidates, NpcMarker?[] XmlMarkers, float Distance = 0, int RespawnSeconds = 0);
public sealed record NpcDefinition(int Template, int Appearance, string Name, int Level, int? ManaRatio);
public sealed record LootRange(float Reach, float PlayerRadius, float TargetRadius);
