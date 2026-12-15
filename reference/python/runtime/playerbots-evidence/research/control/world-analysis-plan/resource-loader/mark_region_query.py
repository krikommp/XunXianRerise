"""Trace read-only XZ cell and mark polygon queries on resident scene resources."""

from math import isfinite, trunc
from struct import pack, unpack


CELL_WIDTH = 16


def _float32(value):
    return unpack("<f", pack("<f", value))[0]


def _valid_coordinate(value):
    return -2**31 <= value < 2**31 and isfinite(value)


def _cell(value):
    return trunc(trunc(value) / CELL_WIDTH)


def _intersections(points, x, z):
    ray_x, ray_z = 8000 - x, -z
    crossings = 0
    for (ax, az), (bx, bz) in zip(points, [*points[1:], points[0]], strict=True):
        edge_x, edge_z = bx - ax, bz - az
        determinant = ray_x * edge_z - ray_z * edge_x
        if determinant == 0:
            continue
        dx, dz = ax - x, az - z
        t = (dx * edge_z - dz * edge_x) / determinant
        u = (dx * ray_z - dz * ray_x) / determinant
        if 0 <= t <= 1 and 0 <= u <= 1:
            crossings += 1
    return crossings


def _bounds(points):
    xs, zs = zip(*points, strict=True)
    return min(xs), min(zs), max(xs), max(zs)


def _candidate(region, bounds):
    min_x, min_z, max_x, max_z = bounds
    result = {key: region[key] for key in ("index", "type", "type_code", "area_id", "area_row",
                                          "parameter_id", "parameter_secondary")}
    result["extent"] = [trunc(max_x) - trunc(min_x), trunc(max_z) - trunc(min_z)]
    return result


def query_mark_region(regions, x, y, z, type_code):
    if not all(map(_valid_coordinate, (x, y, z))):
        raise ValueError("region query coordinates must be finite signed 32-bit values")
    x, y, z = map(_float32, (x, y, z))
    cell_x, cell_z = _cell(x), _cell(z)
    result = {"scope": "offline_mark_region_lookup", "query": [x, y, z], "type_code": type_code,
              "cell": [cell_x, cell_z], "candidates": [], "winner": None}
    geometries, unresolved = [], []
    for region in regions:
        if region["shape"] != "polygon_candidate":
            unresolved.append(region["index"])
            continue
        vertices = [point["position"] for point in region["points"]]
        if not all(_valid_coordinate(px) and _valid_coordinate(pz) for px, _, pz in vertices):
            unresolved.append(region["index"])
            continue
        points = [(_float32(px), _float32(pz)) for px, _, pz in vertices]
        geometries.append((region, points, _bounds(points)))
    if unresolved:
        return {**result, "state": "unresolved_geometry", "unresolved_records": unresolved}
    if not geometries:
        return {**result, "state": "empty_atlas"}
    low_x = min(_cell(bounds[0]) for _, _, bounds in geometries)
    low_z = min(_cell(bounds[1]) for _, _, bounds in geometries)
    high_x = max(_cell(bounds[2]) + 1 for _, _, bounds in geometries)
    high_z = max(_cell(bounds[3]) + 1 for _, _, bounds in geometries)
    if not (low_x * CELL_WIDTH <= x <= high_x * CELL_WIDTH
            and low_z * CELL_WIDTH <= z <= high_z * CELL_WIDTH):
        return {**result, "state": "outside_atlas"}

    matches = [(region, points, bounds) for region, points, bounds in geometries
               if _cell(bounds[0]) <= cell_x <= _cell(bounds[2]) + 1
               and _cell(bounds[1]) <= cell_z <= _cell(bounds[3]) + 1]
    winner = None
    truncated_y = trunc(y)
    for region, points, bounds in matches:
        record = _candidate(region, bounds)
        result["candidates"].append(record)
        if record["type_code"] != type_code:
            record["decision"] = "type_mismatch"
        elif len(matches) == 1:
            record["decision"] = "single_record_type_match"
            winner = record
        else:
            crossings = _intersections(points, x, z)
            record["intersections"] = crossings
            if not crossings % 2:
                record["decision"] = "outside_polygon"
                continue
            secondary = record["parameter_secondary"]
            if secondary is None:
                return {**result, "state": "unresolved_parameter", "unresolved_record": region["index"]}
            if winner is None:
                record["decision"] = "first_polygon_match"
                winner = record
                continue
            selected = winner["parameter_secondary"]
            if secondary < truncated_y and (secondary > selected or truncated_y < selected):
                record["decision"] = "selected_by_height_parameter"
                winner = record
            elif secondary == selected and all(new < old for new, old in zip(record["extent"], winner["extent"], strict=True)):
                record["decision"] = "selected_by_smaller_extent"
                winner = record
            else:
                record["decision"] = "retained_previous_match"
    state = "matched" if winner is not None else "no_match" if matches else "empty_cell"
    return {**result, "state": state, "winner": winner}
