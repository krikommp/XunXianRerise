"""Map a world snapshot to nearby players and objects in stable snapshot order."""
import ctypes as ct
import sys
from pathlib import Path


def _load():
    name = {'win32': 'world_sight.dll', 'darwin': 'libworld_sight.dylib'}.get(sys.platform, 'libworld_sight.so')
    path = Path(__file__).resolve().parents[1] / 'source-server' / 'target' / 'release' / name
    if not path.exists():
        return None
    query = ct.CDLL(str(path)).world_sight_v1
    query.argtypes = [ct.POINTER(ct.c_double), ct.c_size_t] * 2 + [ct.c_double, ct.POINTER(ct.c_ubyte), ct.c_size_t]
    query.restype = ct.c_bool
    return query


_query = _load()


def _indices(eyes, targets, radius):
    def buffer(points):
        return (ct.c_double * (2 * len(points)))(*(v for pair in points for v in pair))

    stride = (len(targets) + 7) // 8
    # Bound temporary output even when many clients share a crowded scene.
    batch = max(1, (1 << 20) // stride)
    coords = buffer(targets)
    for start in range(0, len(eyes), batch):
        chunk = eyes[start:start+batch]
        rows = (ct.c_ubyte * (stride * len(chunk)))()
        if not _query(buffer(chunk), len(chunk), coords, len(targets), radius, rows, len(rows)):
            raise ValueError('invalid world sight query')
        for offset in range(0, len(rows), stride):
            hits = []
            for i, bits in enumerate(rows[offset:offset+stride]):
                while bits:
                    hits.append(i * 8 + (bits & -bits).bit_length() - 1)
                    bits &= bits - 1
            yield hits


def nearby(world, online, radius, *, entry=None):
    peers = tuple(online)
    observers = peers if entry is None else (entry[0],)
    if not observers:
        return
    # A single observer cannot amortize packing the entire scene for FFI.
    if len(observers) == 1 or _query is None:
        limit = radius ** 2
        for observer in observers:
            x, _, z = observer.position_xyz if entry is None else entry[1]
            players = {world.player_auto_ids[p.character_id]: p for p in peers
                       if p is not observer and (p.position_xyz[0] - x) ** 2
                       + (p.position_xyz[2] - z) ** 2 <= limit}
            visible = {}
            for key, obj in world.refresh_objects.items():
                pos = obj['position_xz']
                dx, dz = pos[0] - x, pos[1] - z
                if dx * dx + dz * dz <= limit:
                    visible[key] = obj
            yield observer, players, visible
        return
    objects = tuple(world.refresh_objects.items())
    targets = [(p.position_xyz[0], p.position_xyz[2]) for p in peers]
    eyes = targets.copy()
    targets.extend((obj['position_xz'][0], obj['position_xz'][1]) for _, obj in objects)
    for observer, hits in zip(observers, _indices(eyes, targets, radius), strict=True):
        players, visible = {}, {}
        for i in hits:
            if i < len(peers):
                peer = peers[i]
                if peer is not observer:
                    players[world.player_auto_ids[peer.character_id]] = peer
            else:
                key, obj = objects[i - len(peers)]
                visible[key] = obj
        yield observer, players, visible
