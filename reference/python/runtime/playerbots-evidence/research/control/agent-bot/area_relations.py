"""Read observed DAR directed area relations; connections are not clearance proofs."""
import struct


def triangle_rectangle_overlap(mesh, face, rect):
    """Clip triangle XZ projection to rectangle; result is geometric only."""
    if not 0 <= face < len(mesh.faces):
        raise ValueError('face out of range')
    x, z, width = rect
    if width <= 0:
        raise ValueError('rectangle width must be positive')
    polygon = [(mesh.vertices[i][0], mesh.vertices[i][2]) for i in mesh.faces[face]]
    for axis, bound, direction in ((0, x, 1), (0, x + width, -1),
                                   (1, z, 1), (1, z + width, -1)):
        previous = polygon
        polygon = []
        if not previous:
            break
        for a, b in zip(previous, previous[1:] + previous[:1]):
            da, db = direction * (a[axis] - bound), direction * (b[axis] - bound)
            if da >= 0:
                polygon.append(a)
            if (da < 0 < db) or (db < 0 < da):
                fraction = da / (da - db)
                polygon.append((a[0] + fraction * (b[0] - a[0]),
                                a[1] + fraction * (b[1] - a[1])))
    area = abs(sum(a[0] * b[1] - b[0] * a[1]
                   for a, b in zip(polygon, polygon[1:] + polygon[:1]))) * 0.5 if polygon else 0.0
    return {'polygon': polygon, 'area': area}


class AreaRelations:
    def __init__(self, data):
        if len(data) < 3 or data[:3] != b'dar' or (len(data) - 3) % 16:
            raise ValueError('invalid DAR format')
        self.edges = set(struct.iter_unpack('<QQ', data[3:]))
        if len(self.edges) != (len(data) - 3) // 16:
            raise ValueError('duplicate DAR edge')
        if any(a == b or (b, a) not in self.edges for a, b in self.edges):
            raise ValueError('DAR edges are not reciprocal')

    def mesh_rect_links(self, mesh_id, mesh, rect_tree):
        """Bind exact serialized triangle IDs to DRT nodes; no geometry claims."""
        if not isinstance(mesh_id, int) or not 0 < mesh_id < (1 << 29):
            raise ValueError('invalid validated runtime mesh key')
        nodes = {node.area_id: node for node in rect_tree.nodes}
        links = []
        for triangle, rect_id in sorted(self.edges):
            high, face = triangle >> 32, triangle & 0xffffffff
            if high & 0x80000000 or (high & 0x1fffffff) != mesh_id:
                continue
            rect = nodes.get(rect_id)
            if face >= len(mesh.faces) or rect is None or rect.state != 2:
                raise ValueError('unresolved DAR triangle/rectangle endpoint')
            if face not in mesh.links:
                raise ValueError('DAR triangle not present in mesh link index')
            links.append({'triangle_id': triangle, 'face': face, 'rect_id': rect_id,
                          'rect': (rect.x, rect.z, rect.width), 'state': rect.state})
        return links
