"""Read server SceneTerrain height.float, version 100, without editing assets.

Only rectangle terrain is represented. This is not an Area resolver: overlapping
triangles, bridges and collision surfaces require separate native validation.
"""
import math
import struct


class TerrainHeight:
    def __init__(self, data):
        view = memoryview(data)
        if len(view) < 4 or struct.unpack_from('<I', view)[0] != 100:
            raise ValueError('unknown terrain version')
        offset = 4
        self.tiles = {}
        for x in range(16):
            for z in range(16):
                if offset + 12 > len(view):
                    raise ValueError('truncated tile header')
                tx, tz, count = struct.unpack_from('<III', view, offset)
                offset += 12
                if (tx, tz) != (x, z) or count not in (0, 65536):
                    raise ValueError('unexpected tile header')
                if count:
                    end = offset + count * 4
                    if end > len(view):
                        raise ValueError('truncated tile data')
                    self.tiles[x, z] = view[offset:end]
                    offset = end
        if offset != len(view):
            raise ValueError('unexpected terrain trailing bytes')

    def sample(self, x, z):
        if not (isinstance(x, int) and isinstance(z, int) and 0 <= x < 4096 and 0 <= z < 4096):
            raise ValueError('terrain sample outside scene')
        tile = self.tiles.get((x // 256, z // 256))
        if tile is None:
            raise LookupError('terrain tile missing')
        height = struct.unpack_from('<f', tile, 4 * ((x % 256) * 256 + z % 256))[0]
        if not math.isfinite(height):
            raise ValueError('nonfinite terrain height')
        return height

    def height(self, x, z):
        if not (math.isfinite(x) and math.isfinite(z) and 0 <= x < 4095 and 0 <= z < 4095):
            raise ValueError('terrain point outside supported bounds')
        ix, iz = int(x), int(z)
        dx, dz = x - ix, z - iz
        values = [self.sample(ix, iz), self.sample(ix + 1, iz),
                  self.sample(ix, iz + 1), self.sample(ix + 1, iz + 1)]
        return ((1 - dx) * (1 - dz) * values[0] + dx * (1 - dz) * values[1]
                + (1 - dx) * dz * values[2] + dx * dz * values[3])
