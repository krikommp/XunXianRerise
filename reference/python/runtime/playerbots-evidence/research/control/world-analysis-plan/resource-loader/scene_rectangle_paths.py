"""Audit DRT ID paths against the geometry retained by the offline tree reader."""

from collections import Counter, defaultdict


def rectangle_id_path(area_id):
    depth = ((area_id >> 54) & 0x7f) - 1
    if not 0 <= depth <= 27:
        return None
    return tuple((area_id >> (2 * step)) & 3 for step in reversed(range(depth)))


def geometric_paths(tree):
    paths = {}
    pending = [(tree.root, ())]
    while pending:
        node, path = pending.pop()
        paths[node.area_id] = path
        for child in node.children:
            x_bit = int(child.x != node.x)
            # The quadrant's Z bit is reversed relative to increasing stored Z.
            z_bit = int(child.z == node.z)
            pending.append((child, (*path, x_bit | (z_bit << 1))))
    return paths


class RectanglePaths:
    def __init__(self, tree):
        self.by_path = defaultdict(list)
        self.paths = {}
        self.geometry = geometric_paths(tree)
        for index, node in enumerate(tree.nodes):
            path = rectangle_id_path(node.area_id)
            self.paths[node.area_id] = path
            if path is not None:
                self.by_path[path].append((index, node))

    def lookup(self, area_id):
        path = rectangle_id_path(area_id)
        if path is None:
            return "rectangle_depth_unavailable", None
        for length in range(len(path) + 1):
            candidates = self.by_path.get(path[:length], ())
            if not candidates:
                return "rectangle_path_missing", None
            if len(candidates) != 1:
                return "rectangle_path_ambiguous", None
            found, = candidates
            if length < len(path) and found[1].state != 3:
                return "rectangle_parent_is_leaf", None
        if found[1].area_id != area_id:
            return "rectangle_id_mismatch", None
        return "resolved", found

    def audit(self):
        issues = []
        counts = Counter()
        for area_id, expected in self.paths.items():
            state, found = self.lookup(area_id)
            geometric = self.geometry.get(area_id)
            counts[state] += 1
            if state != "resolved" or geometric != expected:
                issues.append({"area_id_hex": f"0x{area_id:016x}", "lookup_state": state,
                               "id_path": expected, "geometry_path": geometric,
                               "record_index": found[0] if found is not None else None})
        matches = sum(path is not None and self.geometry.get(area_id) == path for area_id, path in self.paths.items())
        return {"records": len(self.paths), "geometry_path_matches": matches,
                "lookup_statuses": dict(counts), "issues": issues}
