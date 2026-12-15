"""Parse the observed preorder DRT tree, retaining leaf state and all depths.

This static candidate is not the server's full triangle-first XYZ resolver and
does not establish that an area is traversable or a route is collision free.
"""
from dataclasses import dataclass, field
import math
import struct


@dataclass
class RectNode:
    x: int
    z: int
    width: int
    area_id: int
    state: int
    children: list = field(default_factory=list)

    def contains(self, x, z):
        return self.x <= x <= self.x + self.width and self.z <= z <= self.z + self.width


class RootedRectTree:
    def __init__(self, data):
        if len(data) < 19 or data[:3] != b'drt' or (len(data) - 3) % 16:
            raise ValueError('invalid DRT format')
        self.root = None
        self.nodes = []
        stack = []
        identities = set()
        for area, x, z, width, state in struct.iter_unpack('<QHHHH', data[3:]):
            if (not (area & (1 << 63)) or not width or width & (width - 1)
                    or x + width > 4096 or z + width > 4096 or state not in (1, 2, 3)):
                raise ValueError('invalid DRT node')
            if area in identities:
                raise ValueError('duplicate DRT area identity')
            identities.add(area)
            node = RectNode(x, z, width, area, state)
            if self.root is None:
                if (x, z, width) != (0, 0, 4096):
                    raise ValueError('invalid DRT root')
                self.root = node
            else:
                while stack and not (stack[-1].width > width and stack[-1].contains(x, z)
                                     and stack[-1].contains(x + width, z + width)):
                    stack.pop()
                if not stack:
                    raise ValueError('DRT node outside root')
                parent = stack[-1]
                if parent.state != 3 or width * 2 != parent.width or len(parent.children) >= 4:
                    raise ValueError('invalid DRT parent')
                if any((c.x, c.z) == (x, z) for c in parent.children):
                    raise ValueError('duplicate DRT quadrant')
                if (x - parent.x) not in (0, width) or (z - parent.z) not in (0, width):
                    raise ValueError('unaligned DRT quadrant')
                parent.children.append(node)
            self.nodes.append(node)
            stack.append(node)

    def area_of(self, x, z):
        if not (math.isfinite(x) and math.isfinite(z)):
            raise ValueError('nonfinite DRT point')
        if not (0 <= x < 4096 and 0 <= z < 4096):
            return None
        node = self.root
        while node.state == 3:
            children = [child for child in node.children if child.contains(x, z)]
            # Shared boundaries can resolve differently by native child order;
            # fail closed until the exact ordering has been validated.
            if len(children) != 1:
                return None
            node = children[0]
        return node
