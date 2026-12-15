"""Compare both mark region reports with independent archive evidence."""

import argparse
import csv
import hashlib
import json
from pathlib import Path

from verify_configured_preload import REFERENCE as ROUTING
from verify_configured_scenes import ENTRIES
from verify_resource_app import CATALOG, check


REFERENCE = CATALOG.parent / "mark-region-coverage"


def verify_structure(world):
    summary = json.loads((REFERENCE / "reference.json").read_bytes())
    files, scenes = world["files"], world["scenes"]
    indexed_regions, preload_points = 0, 0
    for name, fingerprint in summary["projections"].items():
        data = (REFERENCE / name).read_bytes()
        check(hashlib.sha256(data).hexdigest() == fingerprint["sha256"], f"{name}: frozen stream hash")
        check(data.count(b"\n") == fingerprint["rows"], f"{name}: frozen stream row count")
        if name == "archive-mark-index.jsonl":
            for raw in data.splitlines():
                file = json.loads(raw)
                path = file["folder"] + "/mark.xml"
                actual = files[path]["regions"]
                check([int(key) for key, info in scenes.items() if info.get("mark") == path] == file["scene_ids"],
                      f"{path}: linked scene IDs")
                for region, original in zip(actual, file["region_index"], strict=True):
                    check((region["index"], region["type"], region["alias"], region["parameter"],
                           region["untagged_point_count"], region["tagged_point_count"])
                          == (original["index_0based"], original["type_raw"], original["alias_raw"],
                              original["param_raw"], original["polygon_point_count"], original["tagged_point_count"]),
                          f"{path}: region {region['index']}")
                    indexed_regions += 1
                    if original["type_raw"] != "SCN":
                        continue
                    table_row = original["table_121_row"]
                    expected_line = table_row["physical_line_1based"] if table_row else None
                    check((region["area_id"], region["parameter_secondary"]) ==
                          (original["scn_area_id"], original["scn_second_param"]), f"{path}: SCN parameters")
                    for scene_id in file["scene_ids"]:
                        link = next(item for item in scenes[str(scene_id)]["area_links"] if item["index"] == region["index"])
                        check((link["table_row"]["line"] if link["table_row"] else None) == expected_line
                              and bool(link["registered_row"]) == (scene_id in original["effective_scene_ids_in_this_directory"]),
                              f"scene {scene_id}: table 121 link for region {region['index']}")
        elif name == "preloaded-regions.jsonl":
            for raw in data.splitlines():
                original = json.loads(raw)
                path = original["folder"] + "/mark.xml"
                region = files[path]["regions"][original["index_0based"]]
                for point, wanted in zip(region["points"], original["points_in_xml_order"], strict=True):
                    check((point["alias"], point["type"], point["parameter"], point["raw_position"], point["position"])
                          == (wanted["alias"], wanted["type"], wanted["param"], wanted["pos"], wanted["xyz"]),
                          f"{path}: point {point['index']} in region {region['index']}")
                    preload_points += 1
    check(indexed_regions == sum(len(file["regions"]) for file in files.values()), "full archive region coverage")
    return indexed_regions, preload_points


def verify(world, trade):
    routing = json.loads(ROUTING.read_bytes())["routes_if_blank_is_zero"]
    for service, report in (("world", world), ("trade", trade)):
        check(report["configuration"] == ENTRIES[service]
              and report["startup_scene_ids"] == routing[service]["scene_ids_in_table_order"],
              f"{service}: startup routing")
    for key in world.keys() - {"configuration", "host_type", "startup_scene_ids"}:
        check(world[key] == trade[key], f"two lines differ in {key}")
    with CATALOG.open(encoding="utf-8-sig", newline="") as stream:
        records = csv.reader(stream, delimiter="\t")
        next(records)
        expected = {path.removeprefix("resource/scn/"): (int(size), digest)
                    for path, size, digest, *_ in records
                    if path.startswith("resource/scn/") and path.count("/") == 3 and path.endswith("/mark.xml")}
    files = world["files"]
    check(files.keys() == expected.keys(), "fixed scene mark path coverage")
    for path, record in files.items():
        source = record["source"]
        check((source["size_bytes"], source["sha256"]) == expected[path]
              and source["origin"] == "resource/scn/" + path and record["state"] == "parsed", f"{path}: source or layout")
    for scene_id in (*world["startup_scene_ids"], *trade["startup_scene_ids"]):
        scene = world["scenes"][str(scene_id)]
        check(scene["state"] == "parsed" and scene["mark"] in files, f"scene {scene_id}: fixed mark unavailable")
    regions, preload_points = verify_structure(world)
    return {"passed": True, "files": len(files), "scenes": len(world["scenes"]), "regions": regions,
            "preload_points": preload_points,
            "empty_regions": len(world["empty_region_files"]), "region_types": world["region_types"],
            "region_shapes": world["region_shapes"], "files_with_repeated_area_ids": len(world["repeated_area_ids"]),
            "startup_scenes": {line: len(routing[line]["scene_ids_in_table_order"]) for line in ENTRIES}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world", type=Path)
    parser.add_argument("trade", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(json.loads(args.world.read_text(encoding="utf-8-sig")),
                            json.loads(args.trade.read_text(encoding="utf-8-sig"))), indent=2))
