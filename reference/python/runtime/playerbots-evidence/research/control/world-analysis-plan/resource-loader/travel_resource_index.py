"""Read travel definitions and their ordered resource references from a world snapshot."""

from collections import Counter

from area_query import _point
from read_table import parse_int
from resource_mount import describe_member
from scene_areas import AREA_TABLE, SCENE_TABLE
from scene_resources import load_scene_resource
from table_loader import AmbiguousRow, MissingRow, row_key, typed_value


PATH_TABLE = 125
LINK_TABLE = 130
TRAVEL_TABLES = (AREA_TABLE, SCENE_TABLE, PATH_TABLE, LINK_TABLE)


def _cell(row, column):
    return row.cells[column] if len(row.cells) > column else None


def _id(raw):
    try:
        return parse_int(raw) if raw else None
    except ValueError:
        return None


def _array(raw):
    try:
        return list(typed_value(raw, 4)) if raw else [] if raw == "" else None
    except ValueError:
        return None


def _reference(table, key):
    if key is None:
        return {"id": key, "state": "invalid_key"}
    try:
        row = table.row(key)
    except AmbiguousRow:
        return {"id": key, "state": "ambiguous"}
    except MissingRow:
        return {"id": key, "state": "missing"}
    return {"id": key, "state": "resolved", "path": row.path, "line": row.line}


def mark_line_records(root, aliases):
    """Read Mark/Lines and its ordered Points entries for explicit aliases."""
    lines = root.find("./Mark/Lines") if root.tag == "Root" else None
    if lines is None:
        raise ValueError("mark.xml has no Root/Mark/Lines")
    records = []
    for index, line in enumerate(lines.findall("value")):
        alias = line.findtext("Alias", "")
        if alias not in aliases:
            continue
        points = []
        point_nodes = line.find("Points")
        for point_index, point in enumerate(point_nodes if point_nodes is not None else ()):
            pos = point.findtext("Pos")
            points.append({"index": point_index, "pos_raw": pos, "position": _point(pos),
                           "alias": point.findtext("Alias"), "parameter": point.findtext("Param"),
                           "type": point.findtext("Type"), "yaw_raw": point.findtext("Yaw")})
        records.append({"index": index, "alias": alias, "parameter": line.findtext("Param"),
                        "type": line.findtext("Type"), "points_present": point_nodes is not None,
                        "points": points})
    return records


def _line_sources(resources, scenes, aliases):
    by_directory = {}
    for scene_id, row in scenes.by_key.items():
        if scene_id not in scenes.ambiguous and (directory := _cell(row, 0)):
            by_directory.setdefault(directory, []).append(scene_id)
    inventory = set(resources.names("scn"))
    matches, errors, inspected = {}, {}, 0
    for directory, scene_ids in by_directory.items():
        path = f"{directory}/mark.xml"
        if path not in inventory:
            continue
        try:
            member = resources.read("scn", path)
            lines = mark_line_records(load_scene_resource(path, member.data), aliases)
        except (FileNotFoundError, ValueError) as exc:
            errors[path] = str(exc)
            continue
        inspected += 1
        source = describe_member(member)
        for line in lines:
            points = line["points"]
            matches.setdefault(line["alias"], []).append({
                "scene_dir": directory, "scene_ids": scene_ids, "source": source, "line_index": line["index"],
                "parameter": line["parameter"], "type": line["type"], "points_present": line["points_present"],
                "point_count": len(points), "points_with_positions": sum(p["position"] is not None for p in points),
                "first_point": points[0] if points else None, "last_point": points[-1] if points else None,
            })
    return {"mark_files_inspected": inspected, "mark_errors": errors, "matches": matches}


def travel_resource_index(main, resources):
    """Keep physical rows, original cells, and reference positions available for comparison."""
    tables = {table_id: main.table_info(table_id) for table_id in TRAVEL_TABLES}
    result = {"scope": "offline_travel_table_resources", "tables": tables, "links": [], "paths": [], "areas": {}}
    if any(table["status"] not in ("loaded", "empty") for table in tables.values()):
        return {**result, "status": "table_unavailable"}
    areas, scenes, paths, links = (main.manager.table(table_id) for table_id in TRAVEL_TABLES)
    if (areas.registration.key_column, scenes.registration.key_column, paths.registration.key_column,
            links.registration.key_column) != (1, 1, 1, 0) or (
            links.type_code(3), links.type_code(5), areas.type_code(16)) != (4, 4, 4):
        return {**result, "status": "unexpected_table_schema"}

    def area_reference(key):
        reference = _reference(areas, key)
        if reference["state"] == "resolved" and key not in result["areas"]:
            row = areas.row(key)
            scene_ids = _array(_cell(row, 16))
            result["areas"][key] = {**reference, "name": _cell(row, 0), "alias": _cell(row, 2),
                                    "scene_ids_raw": _cell(row, 16),
                                    "scenes": [_reference(scenes, _id(value)) if isinstance(value, str)
                                               else _reference(scenes, value) for value in scene_ids or ()]}
        return reference

    for row in paths.records:
        start, end = (_id(_cell(row, col)) for col in (8, 9))
        result["paths"].append({"path_id": row_key(row, 1), "source": row.path, "line": row.line,
                                "raw_cells": row.cells, "alias": _cell(row, 0),
                                "from_area": area_reference(start), "to_area": area_reference(end)})

    counts = Counter()
    groups = {}
    for row in links.records:
        from_area, to_area = (_id(_cell(row, col)) for col in (1, 2))
        path_ids, area_ids = (_array(_cell(row, col)) for col in (3, 5))
        entry = {"link_id": row_key(row, 0), "source": row.path, "line": row.line, "raw_cells": row.cells,
                 "from_area": area_reference(from_area), "to_area": area_reference(to_area),
                 "path_ids": path_ids, "area_ids": area_ids, "price": _id(_cell(row, 4)), "legs": [], "areas": []}
        if path_ids and from_area is not None and to_area is not None:
            groups.setdefault((from_area, to_area), []).append(
                {key: entry[key] for key in ("link_id", "line", "price", "path_ids")})
        if path_ids is None or area_ids is None:
            counts["invalid_sequence"] += 1
        else:
            entry["sequence_endpoints_match"] = bool(area_ids and [from_area, to_area] == [area_ids[0], area_ids[-1]])
            entry["sequence_length_matches"] = len(path_ids) + 1 == len(area_ids)
            counts["link_endpoint_disagreements"] += not entry["sequence_endpoints_match"]
            counts["link_length_disagreements"] += not entry["sequence_length_matches"]
            entry["areas"] = [area_reference(value if isinstance(value, int) else None) for value in area_ids]
            for index, path_id in enumerate(path_ids):
                leg = _reference(paths, path_id if isinstance(path_id, int) else None)
                counts[f"path_reference_{leg['state']}"] += 1
                expected = area_ids[index:index + 2]
                if leg["state"] == "resolved":
                    registered = paths.row(path_id)
                    endpoints = [_id(_cell(registered, col)) for col in (8, 9)]
                    leg.update(alias=_cell(registered, 0), registered_endpoints=endpoints,
                               sequence_endpoints=expected, endpoints_match=endpoints == expected)
                    counts["path_endpoint_disagreements"] += endpoints != expected
                entry["legs"].append(leg)
            counts.update(f"area_reference_{item['state']}" for item in entry["areas"])
        result["links"].append(entry)
    aliases = {row["alias"] for row in result["paths"] if row["alias"]}
    marks = _line_sources(resources, scenes, aliases)
    for row in result["paths"]:
        matches = marks["matches"].get(row["alias"], ())
        counts["path_rows_with_line_matches" if matches else "path_rows_without_line_matches"] += 1
    ordered_pairs = [{"from_area_id": start, "to_area_id": end,
                      "selected": entries[0], "registrations": entries} for (start, end), entries in groups.items()]
    return {**result, "status": "loaded", "ordered_link_pairs": ordered_pairs,
            "mark_lines": marks, "counts": dict(counts)}
