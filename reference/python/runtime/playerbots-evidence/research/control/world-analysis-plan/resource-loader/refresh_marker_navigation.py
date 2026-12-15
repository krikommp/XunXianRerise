"""Resolve the ordinary nonpositive-distance refresh path from resident resources."""

import math
import re
import struct

from scene_navigation_bindings import sitelist_mesh_key, triangle_area_id


_MESH_GRID_CELL = 16.0
_MESH_INDEX_CACHE = {}


def _float32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def _mesh_grid(navigation):
    requests = tuple(dict.fromkeys(path for path in navigation.requests if path.endswith(".dnm")))
    meshes = tuple(navigation.components[path] for path in requests)
    cache_key = tuple((path, id(mesh)) for path, mesh in zip(requests, meshes))
    cached = _MESH_INDEX_CACHE.get(cache_key)
    if cached is not None:
        return cached[1]
    tolerance = _float32(1e-4)
    grid = {}
    for path, mesh in zip(requests, meshes):
        vertices = mesh["vertices"]
        for face_index, face in enumerate(mesh["faces"]):
            a, b, c = vertices[face[0]], vertices[face[1]], vertices[face[2]]
            min_x = min(a[0], b[0], c[0]) - tolerance
            max_x = max(a[0], b[0], c[0]) + tolerance
            min_z = min(a[2], b[2], c[2]) - tolerance
            max_z = max(a[2], b[2], c[2]) + tolerance
            entry = (path, face_index, a, b, c, min_x, max_x, min_z, max_z)
            gx0 = math.floor(min_x / _MESH_GRID_CELL)
            gx1 = math.floor(max_x / _MESH_GRID_CELL)
            gz0 = math.floor(min_z / _MESH_GRID_CELL)
            gz1 = math.floor(max_z / _MESH_GRID_CELL)
            for gx in range(gx0, gx1 + 1):
                for gz in range(gz0, gz1 + 1):
                    grid.setdefault((gx, gz), []).append(entry)
    if len(_MESH_INDEX_CACHE) >= 32:
        _MESH_INDEX_CACHE.clear()
    _MESH_INDEX_CACHE[cache_key] = (meshes, grid)
    return grid


def _mesh_hits(navigation, x, y, z):
    tolerance = _float32(1e-4)
    candidates = _mesh_grid(navigation).get((math.floor(x / _MESH_GRID_CELL), math.floor(z / _MESH_GRID_CELL)))
    if not candidates:
        return
    for path, face_index, a, b, c, min_x, max_x, min_z, max_z in candidates:
        if not (min_x <= x <= max_x and min_z <= z <= max_z):
            continue
        crosses = (
            _float32((b[0] - a[0]) * (z - a[2]) - (b[2] - a[2]) * (x - a[0])),
            _float32((c[0] - b[0]) * (z - b[2]) - (c[2] - b[2]) * (x - b[0])),
            _float32((a[0] - c[0]) * (z - c[2]) - (a[2] - c[2]) * (x - c[0])),
        )
        if max(crosses) > tolerance:
            continue
        ux, uz = b[0] - a[0], b[2] - a[2]
        vx, vz = c[0] - a[0], c[2] - a[2]
        determinant = ux * vz - uz * vx
        if determinant == 0:
            continue
        u = ((x - a[0]) * vz - (z - a[2]) * vx) / determinant
        v = (ux * (z - a[2]) - uz * (x - a[0])) / determinant
        height = _float32(a[1] + u * (b[1] - a[1]) + v * (c[1] - a[1]))
        if y is None or _float32(abs(height - y)) < 0.5:
            yield path, face_index, height


def skill_ground_point(navigation, point, hint, caster):
    """Resolve a ground click without treating a missing Y as terrain level zero."""
    x, y, z = map(_float32, point)
    if not (0 <= x < 4096 and 0 <= z < 4096 and math.isfinite(y)):
        raise ValueError("invalid ground target")
    surfaces = []
    for path, face, height in _mesh_hits(navigation, x, None, z):
        key = sitelist_mesh_key(path.removeprefix("area/").removesuffix(".dnm"))
        if key is None:
            continue
        node = triangle_area_id(key, face, face in navigation.components[path]["links"])
        # A supplied area is useful only if the triangle contains this X/Z.
        if node == hint:
            return (x, height, z), node
        surfaces.append((height, node))
    if surfaces:
        reference = caster[1] if not y else y
        height, node = min(surfaces, key=lambda pair: abs(pair[0] - reference))
        if abs(height - reference) < .5 or (not y and len(surfaces) == 1 and
                any(_mesh_hits(navigation, *caster))):
            return (x, height, z), node
        if not y and len(surfaces) > 1:
            raise ValueError("ambiguous ground target")
    tree = navigation.components["area/recttree.drt"]
    rectangle = tree.area_of(x, z)
    if rectangle is None or rectangle.state != 1 or _find_rectangle_id(tree, rectangle.area_id) is not rectangle:
        raise ValueError("unavailable ground target")
    ground = navigation.components["area/height.float"].height(x, z)
    if not math.isfinite(ground) or (surfaces and y and abs(ground - y) >= .5):
        raise ValueError("ground target does not match a surface")
    return (x, ground, z), rectangle.area_id


def _find_rectangle_id(tree, area_id):
    if not area_id & (1 << 61):
        return None
    depth = ((area_id >> 54) & 127) - 1
    if not 0 <= depth <= 12:
        return None
    node = tree.root
    for shift in range(2 * (depth - 1), -1, -2):
        quadrant = (area_id >> shift) & 3
        half = node.width // 2
        x = node.x + half * (quadrant & 1)
        z = node.z + half * (1 - (quadrant >> 1))
        node = next((child for child in node.children if (child.x, child.z) == (x, z)), None)
        if node is None:
            return None
    return node if node.area_id == area_id else None


def _rect_path(area_id):
    depth = ((area_id >> 54) & 0x7f) - 1
    if not 0 <= depth <= 27:
        return None
    return tuple((area_id >> (2 * step)) & 3 for step in reversed(range(depth)))


def _neighbor_path(path, direction):
    if path is None:
        return None
    updated = list(path)
    if direction == 0:  # East (+X)
        forks = (0, 2)
        step, deeper = 1, -1
    elif direction == 1:  # West (-X)
        forks = (1, 3)
        step, deeper = -1, 1
    elif direction == 2:  # South (+Z)
        forks = (2, 3)
        step, deeper = -2, 2
    elif direction == 3:  # North (-Z)
        forks = (0, 1)
        step, deeper = 2, -2
    else:
        return None
    for index in range(len(updated) - 1, -1, -1):
        if updated[index] in forks:
            updated[index] += step
            for tail in range(index + 1, len(updated)):
                updated[tail] += deeper
            return tuple(updated)
    return None


def _child_for_quadrant(node, quadrant):
    half = node.width // 2
    x = node.x + half * (quadrant & 1)
    z = node.z + half * (1 - (quadrant >> 1))
    return next((child for child in node.children if (child.x, child.z) == (x, z)), None)


def _find_rect_neighbor(tree, node, direction, ix, iz, prev, blocked_ids=()):
    target_path = _neighbor_path(_rect_path(node.area_id), direction)
    if target_path is None:
        return None
    candidate = tree.root
    for quadrant in target_path:
        if candidate.state != 3:
            break
        candidate = _child_for_quadrant(candidate, quadrant)
        if candidate is None:
            return None
    while candidate.state == 3:
        half = candidate.width / 2.0
        if direction == 0:
            x_bit, z_bit = 0, int(iz < candidate.z + half)
        elif direction == 1:
            x_bit, z_bit = 1, int(iz < candidate.z + half)
        elif direction == 2:
            x_bit, z_bit = int(ix >= candidate.x + half), 1
        else:
            x_bit, z_bit = int(ix >= candidate.x + half), 0
        candidate = _child_for_quadrant(candidate, x_bit | (z_bit << 1))
        if candidate is None:
            return None
    if (candidate is prev or candidate.state != 1 or (candidate.area_id & (1 << 62))
            or candidate.area_id in blocked_ids):
        return None
    if direction in (0, 1):
        if not (candidate.z <= iz <= candidate.z + candidate.width):
            return None
    elif not (candidate.x <= ix <= candidate.x + candidate.width):
        return None
    return candidate


def _exit_edge_from_rect(current, sx, sz, tx, tz):
    """Find the earliest boundary crossing in t in (0, 1] for segment (sx, sz) -> (tx, tz)."""
    x0, x1 = current.x, current.x + current.width
    z0, z1 = current.z, current.z + current.width
    seg_dx, seg_dz = tx - sx, tz - sz
    candidates = []
    if seg_dx > 0:
        t = (x1 - sx) / seg_dx
        if 0 < t <= 1:
            ix = float(x1)
            iz = _float32(sz + t * seg_dz)
            if z0 <= iz <= z1:
                candidates.append((t, 0, ix, iz))
    elif seg_dx < 0:
        t = (x0 - sx) / seg_dx
        if 0 < t <= 1:
            ix = float(x0)
            iz = _float32(sz + t * seg_dz)
            if z0 <= iz <= z1:
                candidates.append((t, 1, ix, iz))
    if seg_dz > 0:
        t = (z1 - sz) / seg_dz
        if 0 < t <= 1:
            ix = _float32(sx + t * seg_dx)
            iz = float(z1)
            if x0 <= ix <= x1:
                candidates.append((t, 2, ix, iz))
    elif seg_dz < 0:
        t = (z0 - sz) / seg_dz
        if 0 < t <= 1:
            ix = _float32(sx + t * seg_dx)
            iz = float(z0)
            if x0 <= ix <= x1:
                candidates.append((t, 3, ix, iz))
    if not candidates:
        return "no_exit_edge", None, None, None
    candidates.sort(key=lambda item: item[0])
    if len(candidates) > 1 and abs(candidates[1][0] - candidates[0][0]) <= 1e-6:
        return "corner_unverified", None, None, None
    _, direction, ix, iz = candidates[0]
    return "edge", direction, ix, iz


def _solve_positive_distance_rect(tree, start, x, z, distance, direction_draw, blocked_ids=()):
    deg = direction_draw % 360
    radians = _float32(deg * _float32(math.pi / 180.0))
    dx = _float32(math.sin(radians))
    dz = _float32(-math.cos(radians))
    dist = _float32(distance)
    norm = _float32(math.hypot(dx, dz))
    if norm == 0.0:
        return "invalid_direction", None, None, None, -1.0, 0
    ux = _float32(dx / norm)
    uz = _float32(dz / norm)
    tx = _float32(x + _float32(ux * dist))
    tz = _float32(z + _float32(uz * dist))
    current = start
    prev = None
    last_pt = (x, z)
    for steps in range(1000):
        x0, x1 = current.x, current.x + current.width
        z0, z1 = current.z, current.z + current.width
        if x0 <= tx < x1 and z0 <= tz < z1:
            branch = "same_rectangle" if steps == 0 else "crossed_rectangle"
            return branch, current, tx, tz, dist, steps
        sx, sz = last_pt
        edge_status, direction, ix, iz = _exit_edge_from_rect(current, sx, sz, tx, tz)
        if edge_status != "edge":
            return edge_status, None, None, None, -1.0, steps
        neighbor = _find_rect_neighbor(tree, current, direction, ix, iz, prev, blocked_ids)
        if neighbor is not None:
            prev = current
            current = neighbor
            last_pt = (_float32(ix), _float32(iz))
            continue
        step_dx = _float32(ix - sx)
        step_dz = _float32(iz - sz)
        seg_len = _float32(math.hypot(step_dx, step_dz))
        if seg_len > _float32(0.1):
            fx = _float32(ix - _float32(ux * _float32(0.1)))
            fz = _float32(iz - _float32(uz * _float32(0.1)))
        elif seg_len > 0:
            fx = _float32(sx + _float32(0.5 * step_dx))
            fz = _float32(sz + _float32(0.5 * step_dz))
        else:
            fx, fz = sx, sz
        resolved_dist = _float32(math.hypot(fx - x, fz - z))
        return "blocked_truncated", current, fx, fz, resolved_dist, steps
    return "step_limit_exceeded", None, None, None, -1.0, 1000


def test_rectangle_line(tree, start_node, orig_x, orig_z, target_x, target_z, blocked_ids=()):
    """Verify straight-line reachability across walkable recttree leaves (no truncation)."""
    if (tree is None or start_node is None or start_node.state != 1
            or (start_node.area_id & (1 << 62)) or start_node.area_id in blocked_ids):
        return "start_blocked", None
    ox, oz = _float32(orig_x), _float32(orig_z)
    tx, tz = _float32(target_x), _float32(target_z)
    current = start_node
    prev = None
    last_pt = (ox, oz)
    for steps in range(1000):
        x0, x1 = current.x, current.x + current.width
        z0, z1 = current.z, current.z + current.width
        if x0 <= tx < x1 and z0 <= tz < z1:
            return ("same_rectangle" if steps == 0 else "crossed_rectangle"), current
        sx, sz = last_pt
        edge_status, direction, ix, iz = _exit_edge_from_rect(current, sx, sz, tx, tz)
        if edge_status != "edge":
            return edge_status, None
        neighbor = _find_rect_neighbor(tree, current, direction, ix, iz, prev, blocked_ids)
        if neighbor is None:
            return "blocked", None
        prev = current
        current = neighbor
        last_pt = (_float32(ix), _float32(iz))
    return "step_limit_exceeded", None


def _segment_face_interval(mesh, face, origin, destination):
    vertices = [mesh["vertices"][index] for index in mesh["faces"][face]]
    first, last = 0.0, 1.0
    for left, right in zip(vertices, vertices[1:] + vertices[:1]):
        dx, dz = right[0] - left[0], right[2] - left[2]
        start = dx * (origin[2] - left[2]) - dz * (origin[0] - left[0])
        end = dx * (destination[2] - left[2]) - dz * (destination[0] - left[0])
        if min(start, end) > 0:
            return None
        if start > 0:
            first = max(first, start / (start - end))
        elif end > 0:
            last = min(last, start / (start - end))
    return (first, last) if first <= last else None


def test_mesh_line(navigation, origin, destination):
    """Verify that a ground segment stays on adjacent faces of one mesh."""
    return bool(mesh_line_points(navigation, origin, destination))


def mesh_line_points(navigation, origin, destination):
    """Return the ordered ground segment, including rounded triangle crossings."""
    source = list(_mesh_hits(navigation, *origin))
    target = list(_mesh_hits(navigation, *destination))
    if len(source) != 1 or len(target) != 1 or source[0][0] != target[0][0]:
        return ()
    path, first, _ = source[0]
    _, last, _ = target[0]
    mesh = navigation.components[path]
    initial = _segment_face_interval(mesh, first, origin, destination)
    if initial is None or initial[0] > 1e-8:
        return ()
    doors = {frozenset((a, b)) for _, a, b in mesh["doors"]}
    pending = [(first, initial)]
    reached = {first: None}
    while pending:
        face, interval = pending.pop()
        if face == last and interval[1] >= 1 - 1e-8:
            points = [destination]
            while face != first:
                face, fraction = reached[face]
                point = tuple(_float32(a + (b - a) * fraction) for a, b in zip(origin, destination))
                if point != points[-1]:
                    points.append(point)
            points.append(origin)
            return tuple(reversed(points))
        for neighbor in mesh["neighbors"][face]:
            if neighbor == 0xffffffff or neighbor in reached or frozenset((face, neighbor)) in doors:
                continue
            adjacent = _segment_face_interval(mesh, neighbor, origin, destination)
            if (adjacent is not None and adjacent[1] >= interval[1] - 1e-8
                    and max(interval[0], adjacent[0]) <= min(interval[1], adjacent[1]) + 1e-8):
                reached[neighbor] = face, interval[1]
                pending.append((neighbor, adjacent))
    return ()


def trim_ground_path(points, stopping_distance):
    """PathType::UpdatePathLength trims XZ segments from the target backwards."""
    total = 0.0
    for start, end in zip(reversed(points[:-1]), reversed(points)):
        delta = tuple(_float32(b - a) for a, b in zip(start, end))
        length = _float32(math.hypot(delta[0], delta[2]))
        total = _float32(total + length)
        if length > 0 and total >= stopping_distance:
            remaining = _float32(total - stopping_distance)
            return tuple(_float32(a + _float32(_float32(d / length) * remaining)) for a, d in zip(start, delta))
    raise ValueError("ground path does not reach the attack stop distance")


def resolve_refresh_marker(navigation, arguments, marker, *, direction_draw=None, blocked_rect_ids=()):
    if marker is None:
        return {"status": "marker_unavailable"}
    if arguments.get("literal_marker_position"):
        return {"status": "literal_position_branch"}
    if arguments["distance"] > 0 and direction_draw is None:
        return {"status": "positive_distance_branch"}
    if navigation is None:
        return {"status": "navigation_unavailable"}
    position = marker["position"]
    if position is None:
        return {"status": "invalid_marker_position"}
    try:
        x, y, z = map(_float32, position)
        if not all(map(math.isfinite, (x, y, z))):
            raise ValueError("non-finite marker")
        hits = list(_mesh_hits(navigation, x, y, z))
    except (OverflowError, ValueError):
        return {"status": "invalid_marker_or_mesh_coordinates"}

    raw_yaw = marker["yaw_raw"]
    token = re.match(r"\s*([+-]?[0-9]+)", raw_yaw or "")
    try:
        yaw = int(token[1]) if token else None
    except ValueError:
        yaw = None
    if yaw is None or not -(2**31) <= yaw <= 2**31 - 181:
        return {"status": "marker_yaw_unresolved", "marker_xyz_float32": [x, y, z]}
    result = {"marker_xyz_float32": [x, y, z], "portal_xz": [x, z], "portal_yaw": (yaw + 180) % 360}
    if arguments["distance"] > 0:
        if hits:
            return {**result, "status": "positive_distance_mesh_unverified",
                    "mesh_faces": [{"path": path, "face_index": face} for path, face, _ in hits]}
        tree = navigation.components["area/recttree.drt"]
        start = tree.area_of(x, z)
        if start is None or _find_rectangle_id(tree, start.area_id) is not start:
            return {"status": "rectangle_unresolved", "marker_xyz_float32": [x, y, z]}
        if start.state != 1 or start.area_id & (1 << 62):
            return {"status": "positive_distance_start_unverified", "marker_xyz_float32": [x, y, z],
                    "start_navigation_id": f"0x{start.area_id:016x}"}
        branch, final_node, fx, fz, resolved_dist, steps = _solve_positive_distance_rect(
            tree, start, x, z, arguments["distance"], direction_draw, blocked_ids=blocked_rect_ids,
        )
        if branch not in ("same_rectangle", "crossed_rectangle", "blocked_truncated"):
            return {"status": f"positive_distance_{branch}", "marker_xyz_float32": [x, y, z],
                    "start_navigation_id": f"0x{start.area_id:016x}"}
        result.update(
            status="rectangle_bound",
            navigation_id=f"0x{final_node.area_id:016x}",
            portal_xz=[fx, fz],
            rectangle={"x": final_node.x, "z": final_node.z, "width": final_node.width, "state": final_node.state},
            positive_distance={
                "requested_distance": _float32(arguments["distance"]),
                "direction_draw": direction_draw,
                "angle_degrees": direction_draw % 360,
                "start_navigation_id": f"0x{start.area_id:016x}",
                "branch": branch,
                "resolved_distance": resolved_dist,
                "steps": steps,
            },
        )
        try:
            result["terrain_height_at_portal_xz"] = navigation.components["area/height.float"].height(fx, fz)
        except (LookupError, ValueError):
            result["terrain_height_at_portal_xz"] = None
        return result
    if hits:
        if len(hits) != 1:
            return {**result, "status": "mesh_ambiguous",
                    "mesh_faces": [{"path": path, "face_index": face} for path, face, _ in hits]}
        (path, face, height), = hits
        key = sitelist_mesh_key(path.removeprefix("area/").removesuffix(".dnm"))
        if key is None:
            return {**result, "status": "mesh_candidate", "mesh_face": {"path": path, "face_index": face}}
        linked = face in navigation.components[path]["links"]
        return {**result, "status": "mesh_bound", "navigation_id": f"0x{triangle_area_id(key, face, linked):016x}",
                "mesh_face": {"path": path, "face_index": face, "height": height, "linked": linked}}

    tree = navigation.components["area/recttree.drt"]
    node = tree.area_of(x, z)
    if node is None:
        return {"status": "rectangle_unresolved", "marker_xyz_float32": [x, y, z]}
    if _find_rectangle_id(tree, node.area_id) is not node:
        return {"status": "rectangle_id_unresolved", "marker_xyz_float32": [x, y, z]}
    result.update(status="rectangle_bound", navigation_id=f"0x{node.area_id:016x}",
                  rectangle={"x": node.x, "z": node.z, "width": node.width, "state": node.state})
    try:
        result["terrain_height_at_portal_xz"] = navigation.components["area/height.float"].height(x, z)
    except (LookupError, ValueError):
        result["terrain_height_at_portal_xz"] = None
    return result
