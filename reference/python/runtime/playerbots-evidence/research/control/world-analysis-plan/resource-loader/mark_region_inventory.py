"""Audit fixed scene marks and their links to scene and area tables."""

from collections import Counter
from xml.etree.ElementTree import ParseError

from preload_refresh import configured_host_type, startup_candidates
from read_table import resource_path
from resource_mount import describe_member
from scene_areas import SceneAreaIndex
from scene_mark_regions import mark_regions
from scene_resources import load_scene_resource
from table_loader import TableManager


def _read_mark(resources, path):
    member = resources.read("scn", path)
    source = describe_member(member)
    try:
        mark = load_scene_resource(path, member.data)
        if mark.tag == "Root" and mark.find("./Mark") is not None and mark.find("./Mark/Regions") is None:
            return {"state": "missing_regions", "source": source, "regions": []}
        regions = mark_regions(mark, None)
    except (ParseError, UnicodeError, ValueError) as exc:
        return {"state": "invalid_mark", "source": source, "error": str(exc), "regions": []}
    return {"state": "parsed", "source": source, "regions": regions}


def _row_source(row):
    return None if row is None else {"path": row.path, "line": row.line}


def inventory_mark_regions(resources, configuration=None):
    tables = TableManager.load(lambda path: resources.read("mb", path), [121, 123])
    areas, scenes = tables.table(121), tables.table(123)
    area_index = SceneAreaIndex.from_tables(scenes, areas)
    files = {name: _read_mark(resources, name) for name in resources.names("scn")
             if name.count("/") == 1 and name.endswith("/mark.xml")}
    scene_reports = {}
    for scene_id, row in scenes.by_key.items():
        try:
            path = resource_path(row.cells[0]) + "/mark.xml"
        except (IndexError, ValueError):
            scene_reports[scene_id] = {"state": "invalid_directory", "scene_row": row.line}
            continue
        record = files.get(path)
        scoped = area_index.scenes.get(scene_id)
        registered = dict(scoped.registered) if scoped is not None else {}
        joins = []
        for region in record["regions"] if record else ():
            if region["type"] != "SCN":
                continue
            area_id = region["area_id"]
            joins.append({"index": region["index"], "area_id": area_id,
                          "table_row": _row_source(areas.by_key.get(area_id) if area_id else None),
                          "registered_row": _row_source(registered.get(area_id) if area_id else None)})
        scene_reports[scene_id] = {"state": record["state"] if record else "missing_mark",
                                   "scene_row": row.line, "mark": path, "area_links": joins}
    host = configured_host_type(configuration)
    selected = [row["scene_id"] for row in startup_candidates(scenes, host)
                if row["native_route"] == "eligible_for_construction"]
    region_types, shapes = Counter(), Counter()
    repeated_area_ids = {}
    for path, file in files.items():
        area_counts = Counter()
        for region in file["regions"]:
            region_types[region["type"] or ""] += 1
            shapes[region["shape"]] += 1
            if region["area_id"]:
                area_counts[region["area_id"]] += 1
        repeated = {key: count for key, count in area_counts.items() if count > 1}
        if repeated:
            repeated_area_ids[path] = repeated
    return {"scope": "offline_fixed_scene_mark_regions", "configuration": configuration["entry"] if configuration else None,
            "host_type": host, "startup_scene_ids": selected, "scene_area_index": area_index.summary(),
            "file_states": dict(Counter(file["state"] for file in files.values())), "region_types": dict(region_types),
            "empty_region_files": [path for path, file in files.items() if file["state"] == "parsed" and not file["regions"]],
            "region_shapes": dict(shapes), "repeated_area_ids": repeated_area_ids,
            "files": files, "scenes": scene_reports}
