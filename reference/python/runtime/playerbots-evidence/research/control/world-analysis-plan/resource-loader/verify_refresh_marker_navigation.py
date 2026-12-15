"""Compare every zero-distance marker result with the frozen raw navigation audit."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import tarfile
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "area-resource-query"), str(HERE.parent / "batch1-table-reader")]
from area_query import build_mark_aliases
from refresh_marker_navigation import resolve_refresh_marker
from scene_resources import load_scene_resource
from verify_resource_app import CATALOG, WORLD, check


def verify(archive):
    baseline = CATALOG.parent / "refresh-navigation-audit"
    reference = json.loads((baseline / "reference.json").read_bytes())
    raw_points = (baseline / "points.jsonl").read_bytes()
    frozen_points = reference["ordered_points"]
    check(len(raw_points) == frozen_points["size_bytes"]
          and hashlib.sha256(raw_points).hexdigest() == frozen_points["sha256"], "point reference digest differs")
    points = [json.loads(line) for line in raw_points.splitlines()]
    expected = {WORLD + path: value for path, value in reference["archive_members"].items()}
    prefix = WORLD + "resource/scn/fb_xiaosangcun/"
    components = {}
    with tarfile.open(archive, "r|gz") as source:
        for member in source:
            if member.name not in expected:
                continue
            path = member.name.removeprefix(prefix)
            check(member.isfile() and path not in components, f"invalid scene member {member.name}")
            raw = source.extractfile(member).read()
            frozen = expected[member.name]
            check(len(raw) == frozen["size_bytes"] and hashlib.sha256(raw).hexdigest() == frozen["sha256"],
                  f"scene member digest differs: {path}")
            components[path] = load_scene_resource(path, raw)
    check(len(components) == len(expected), "incomplete scene resources")
    paths = [f"area/{item['id']}.dnm" for item in components["area/sitelist.txt"]["sites"]]
    navigation = SimpleNamespace(components=components, requests=paths)
    groups = build_mark_aliases(components["mark.xml"])
    markers = {point["node_number"]: point for group in groups.values() for point in group}
    check(len(points) == frozen_points["rows"] == 126, "unexpected reference count")
    for point in points:
        marker = markers[point["xml_node"]]
        where = f"{point['kind']} key {point['refresh_key']} attempt {point['attempt_index']}"
        check(marker["pos_raw"] == point["pos_raw"], f"{where}: marker source")
        bound = resolve_refresh_marker(navigation, {"distance": 0}, marker)
        leaf, = point["rectangle"]["closed_bound_candidates"]
        check(point["classification"] == "unique_rectangle_after_mesh_exclusion"
              and bound["status"] == "rectangle_bound"
              and bound["marker_xyz_float32"] == point["xyz_float32"]
              and bound["navigation_id"] == leaf["area_id_hex"]
              and bound["rectangle"] == {field: leaf[field] for field in ("x", "z", "width", "state")},
              f"{where}: navigation binding differs")
    npc = resolve_refresh_marker(navigation, {"distance": 0}, markers[points[0]["xml_node"]])
    check(npc["terrain_height_at_portal_xz"] == reference["height_witness"]["bilinear"], "terrain height differs")
    return {"bound_points": len(points), "npc_6110_height": npc["terrain_height_at_portal_xz"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive)))
