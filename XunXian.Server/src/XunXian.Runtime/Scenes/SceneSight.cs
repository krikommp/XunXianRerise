using XunXian.Core;
using XunXian.Gameplay.Skills;

namespace Server;

public sealed record SightSnapshotPeer(ulong CharacterId, int AutoId, Vec3F Position);

public sealed record SightSnapshotObject(int ObjectId, float X, float Z);

public sealed record SightQueryResult(
    SightSnapshotPeer Observer,
    Dictionary<int, SightSnapshotPeer> NearbyPlayers,
    Dictionary<int, SightSnapshotObject> NearbyObjects);

public static class SceneSight
{
    public static IEnumerable<SightQueryResult> Nearby(
        IEnumerable<SightSnapshotPeer> onlinePeers,
        IEnumerable<SightSnapshotObject> sceneObjects,
        double radius,
        SightSnapshotPeer? singleObserver = null)
    {
        var peers = onlinePeers.ToArray();
        var objects = sceneObjects.ToArray();
        var observers = singleObserver != null ? [singleObserver] : peers;
        double limitSq = radius * radius;

        foreach (var observer in observers)
        {
            double x = observer.Position.X;
            double z = observer.Position.Z;

            var players = new Dictionary<int, SightSnapshotPeer>();
            foreach (var p in peers)
            {
                if (p.CharacterId == observer.CharacterId) continue;
                double dx = p.Position.X - x;
                double dz = p.Position.Z - z;
                if (dx * dx + dz * dz <= limitSq)
                {
                    players[p.AutoId] = p;
                }
            }

            var visible = new Dictionary<int, SightSnapshotObject>();
            foreach (var obj in objects)
            {
                double dx = obj.X - x;
                double dz = obj.Z - z;
                if (dx * dx + dz * dz <= limitSq)
                {
                    visible[obj.ObjectId] = obj;
                }
            }

            yield return new SightQueryResult(observer, players, visible);
        }
    }
}
