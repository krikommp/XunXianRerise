"""Replay ordinary NPC placement with supplied occupancy and spatial registration inputs."""

from refresh_marker_navigation import _find_rectangle_id


OFFSETS = ((0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75))
TYPE_TWO_SAMPLE = {
    82: "e5ff732cae2b2cc4a1c83bfd13a9a3d646ab1f8f08b83deae81f10d08620e218",
    83: "d5a12bb3c1ac54bb690671fc08d3b9932b4f7c0d19685020708799a38631b43a",
}


def has_verified_type_two_registration(template, tables):
    if template != 6110:
        return False
    for table_id, digest in TYPE_TWO_SAMPLE.items():
        table = tables.get(table_id)
        if table is None or tuple(member["sha256"] for member in table.members) != (digest,):
            return False
    return True


def search_cells(x, z):
    yield x, z
    for radius in range(1, 5):
        for edge_x in range(x - radius, x + radius + 1):
            yield edge_x, z - radius
            yield edge_x, z + radius
        for edge_z in range(z - radius + 1, z + radius):
            yield x - radius, edge_z
            yield x + radius, edge_z


def _cell(value):
    if not isinstance(value, list) or len(value) != 2 or any(type(axis) is not int for axis in value):
        raise ValueError("cell must be two integers")
    return tuple(value)


def _occupied(occupancy):
    fields = [occupancy.get(name, []) for name in ("marked", "counts", "line_rejections")]
    if any(not isinstance(value, list) for value in fields):
        raise ValueError("marked, counts and line_rejections must be arrays")
    marks, entries, rejections = fields
    marked = {_cell(cell) for cell in marks}
    counts = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("counts entries must be objects")
        cell = _cell(entry.get("cell"))
        count = entry.get("count")
        if type(count) is not int or count < 0 or cell in counts:
            raise ValueError("counts require distinct cells and nonnegative integers")
        counts[cell] = count
    failed = {_cell(cell) for cell in rejections}
    return marked, counts, failed


def _in_rectangle(node, x, z):
    return node.x < x < node.x + node.width and node.z < z < node.z + node.width


def _search(node, x, z, axis_size, marked, counts, forced_failures):
    origin = int(x), int(z)
    trace = []
    for cell in search_cells(*origin):
        cx, cz = cell
        count = counts.get(cell, 0)
        row = {"cell": list(cell), "count": count}
        trace.append(row)
        if not (0 <= cx < axis_size and 0 <= cz < axis_size) or cell in marked or count > 3:
            row["status"] = "filtered"
            continue
        if cell == origin and count == 0:
            row["status"] = "original_point"
            return "found", [x, z], trace
        dx, dz = OFFSETS[count]
        candidate = cx + dx, cz + dz
        row["target_xz"] = list(candidate)
        if cell in forced_failures:
            marked.add(cell)
            row["status"] = "line_rejected"
            continue
        if (node.state == 1 and not node.area_id & (1 << 62)
                and _in_rectangle(node, x, z) and _in_rectangle(node, *candidate)):
            row["status"] = "same_rectangle_line"
            return "found", list(candidate), trace
        row["status"] = "line_result_required"
        return "line_result_required", None, trace
    return "exhausted", [x, z], trace


def replay_npc_free_point(navigation, attempt, occupancy, dummy_result=None, *, type_two_dummy=False):
    """Recompute static placement under an explicit, immutable input snapshot."""
    marked, counts, failures = _occupied(occupancy)
    if dummy_result is not None and (type(dummy_result) is not int or not -(2**31) <= dummy_result < 2**31):
        raise ValueError("dummy_result must be a signed 32-bit integer")
    if dummy_result is not None and not type_two_dummy:
        raise ValueError("dummy_result requires a verified type 2 registration path")
    bound = attempt["marker_navigation"]
    if navigation is None or bound["status"] != "rectangle_bound":
        return {"status": "unresolved_start_navigation"}
    if attempt["template_status"] != "found":
        return {"status": "unresolved_template"}
    tree = navigation.components["area/recttree.drt"]
    node = _find_rectangle_id(tree, int(bound["navigation_id"], 16))
    if node is None:
        return {"status": "unresolved_start_navigation"}
    depth = navigation.components["area/sitelist.txt"]["trailer"]
    if not 0 <= depth <= 31:
        return {"status": "unresolved_space_extent"}
    initial_marked = marked.copy()
    status, chosen, trace = _search(node, *bound["portal_xz"], 1 << depth, marked, counts, failures)
    result = {"status": status, "checked_cells": trace, "added_marks": [list(cell) for cell in sorted(marked - initial_marked)]}
    if chosen is None:
        return result
    x, z = chosen
    result.update({"xz": chosen, "navigation_id": bound["navigation_id"], "space_cell": [int(x), int(z)]})
    try:
        result["terrain_y"] = navigation.components["area/height.float"].height(x, z)
    except (LookupError, ValueError):
        return {**result, "registration": {"status": "terrain_height_unavailable"}}
    if type_two_dummy:
        if dummy_result is None:
            result["registration"] = {"status": "dummy_result_required", "dummy_type": 2}
        elif dummy_result < 0:
            result["registration"] = {"status": "dummy_failed", "dummy_type": 2, "build_result": -7}
        else:
            result["registration"] = {"status": "dummy_id_saved", "dummy_type": 2, "dummy_id": dummy_result}
    return result
