"""Read serialized mark regions, retaining their XML order and tagged points."""

import re

from area_query import _point
from read_table import parse_int


REGION_TYPES = {"SCN": 0, "SCRIPT": 2, "SOUND": 3, "FLY_LIMIT": 4, "FLY_CANNOT": 5}


def _parameter_integer(text):
    decimal = re.match(r"[ \t\n\r\f\v]*([+-]?[0-9]+)", text)
    if not decimal:
        return 0
    try:
        return parse_int(decimal[1])
    except ValueError:
        return None


def mark_regions(mark, business_areas):
    sections = mark.findall("./Mark/Regions")
    if mark.tag != "Root" or len(sections) != 1:
        raise ValueError("expected one Root/Mark/Regions section")
    registered = dict(business_areas.registered) if business_areas is not None else {}
    records = []
    for index, node in enumerate(sections[0].findall("value")):
        kind = node.findtext("Type")
        parameter = node.findtext("Param")
        parts = (parameter or "").split("*", 2)
        parameter_id = _parameter_integer(parts[0])
        secondary = _parameter_integer(parts[1]) if len(parts) > 1 else 0
        area_id = parameter_id if kind == "SCN" else None
        row = registered.get(area_id) if area_id else None
        points = []
        for number, item in enumerate(node.findall("./Points/value")):
            raw_position = item.findtext("Pos")
            points.append({"index": number, "alias": item.findtext("Alias"), "type": item.findtext("Type"),
                           "parameter": item.findtext("Param"), "raw_position": raw_position,
                           "position": _point(raw_position), "yaw": item.findtext("Yaw"),
                           "x": item.findtext("X"), "y": item.findtext("Y")})
        untagged = sum(not item["type"] for item in points)
        shape = "polygon_candidate"
        if any(item["position"] is None for item in points):
            shape = "invalid_vertex_position"
        elif len(points) < 3:
            shape = "insufficient_vertices"
        records.append({"index": index, "type": kind, "alias": node.findtext("Alias"), "parameter": parameter,
                        "type_code": REGION_TYPES.get(kind, -1), "parameter_id": parameter_id,
                        "parameter_secondary": secondary,
                        "area_id": area_id, "area_row": {"path": row.path, "line": row.line} if row is not None else None,
                        "shape": shape, "vertex_count": len(points), "untagged_point_count": untagged,
                        "tagged_point_count": len(points) - untagged,
                        "points": points})
    return records


def replay_area_entry(regions, expected_area, scene_instance_id, actor_id, positions):
    """Exercise a single ordinary area using XZ projection and a local observation callback."""
    region, = (record for record in regions if record["type"] == "SCN")
    if region["area_id"] != expected_area or region["area_row"] is None:
        raise ValueError("fixture requires a single registered SCN region matching the requested area")
    vertices = [item["position"] for item in region["points"]]
    if len(vertices) < 3 or any(point is None for point in vertices):
        raise ValueError("fixture requires valid polygon vertices")

    entries = []

    def on_area_entry(instance_id, area_id, test_actor_id):
        entries.append({"instance_id": instance_id, "area_id": area_id, "test_actor_id": test_actor_id})

    steps = []
    current = None
    for sample, candidate in positions:
        if current is not None and current == candidate:
            outcome, checked = "already_in_area", False
        else:
            checked = True
            inside = _contains_xz(vertices, sample["x"], sample["z"])
            if not inside or candidate != expected_area:
                outcome = "candidate_mismatch" if candidate is not None or inside else "outside"
            else:
                current = expected_area
                on_area_entry(scene_instance_id, current, actor_id)
                outcome = "entered"
        steps.append({**sample, "candidate": candidate, "geometry_checked": checked, "state": outcome,
                      "member_area_id": current, "callback_count": len(entries)})
    return {"scope": "offline_single_area_entry_fixture", "area": region, "steps": steps,
            "callbacks": entries}


def _contains_xz(vertices, x, z):
    inside = False
    for left, right in zip(vertices, [*vertices[1:], vertices[0]], strict=True):
        ax, _, az = left
        bx, _, bz = right
        cross = (x - ax) * (bz - az) - (z - az) * (bx - ax)
        if cross == 0 and min(ax, bx) <= x <= max(ax, bx) and min(az, bz) <= z <= max(az, bz):
            raise ValueError("fixture coordinates must be away from polygon edges")
        if (az > z) != (bz > z) and x < ax + (bx - ax) * (z - az) / (bz - az):
            inside = not inside
    return inside
