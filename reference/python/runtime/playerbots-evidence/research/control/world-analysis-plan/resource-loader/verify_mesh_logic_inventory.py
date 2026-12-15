"""Verify both configured mesh logic inventories against independent archive bytes."""

import argparse
import hashlib
import json
from pathlib import Path

from verify_configured_preload import REFERENCE as ROUTING
from verify_configured_scenes import ENTRIES, PRELOAD_REFERENCE
from verify_resource_app import CATALOG, check


REFERENCE = CATALOG.parent / "dnm-logic-reference"
SCENE_PREFIX = "resource/scn/"


def verify(world, trade):
    frozen = json.loads((REFERENCE / "reference.json").read_bytes())
    nav = {row["scene_id"]: row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]}
    routes = json.loads(ROUTING.read_bytes())["routes_if_blank_is_zero"]
    startup_counts = {}
    for service, report in (("world", world), ("trade", trade)):
        ids = routes[service]["scene_ids_in_table_order"]
        check(report["configuration"] == ENTRIES[service] and [row["scene_id"] for row in report["startup"]] == ids,
              f"{service}: configured scene selection")
        for row in report["startup"]:
            expected = nav[row["scene_id"]]
            check(row["meshes"] == [f"{expected['scene_folder']}/area/{name}" for name in expected["dnm_request_order"]],
                  f"{service}: scene {row['scene_id']} named meshes")
        startup_counts[service] = sum(len(row["meshes"]) for row in report["startup"])
        check(startup_counts[service] == frozen["by_default_request_scope"][service]["meshes"]
              and not any(report["meshes"][path]["records"] for row in report["startup"] for path in row["meshes"]),
              f"{service}: default mesh logic coverage")
    for key in ("meshes", "sites", "errors", "unavailable_references"):
        check(world[key] == trade[key], f"configured inventories differ in {key}")

    projection = frozen["mesh_inventory"]
    stream = (REFERENCE / projection["path"]).read_bytes()
    check(len(stream) == projection["size_bytes"] and hashlib.sha256(stream).hexdigest() == projection["sha256"],
          "frozen mesh record integrity")
    meshes, original_paths = world["meshes"], set()
    for line in stream.splitlines():
        expected = json.loads(line)
        path = expected["path"].removeprefix(SCENE_PREFIX)
        original_paths.add(path)
        mesh = meshes[path]
        source = mesh["source"]
        check(source["origin"] == expected["path"] and source["size_bytes"] == expected["size_bytes"]
              and source["sha256"] == expected["sha256"] and mesh["face_count"] == expected["face_count"],
              f"{path}: original member bytes or face count")
        check(mesh["records"] == [{"record_index": index, **row} for index, row in enumerate(expected["records"])],
              f"{path}: original record offsets, indices and string bytes")
        bad = expected["out_of_range_record_indices"]
        check(mesh["invalid_bindings"] == bad and mesh["effective_records"] ==
              {str(row["face_index"]): index for index, row in enumerate(expected["records"]) if index not in bad}
              and mesh["repeated_faces"] ==
              {str(row["face_index"]): len(row["record_indices"]) for row in expected["duplicate_faces"]
               if row["active_record_index"] is not None},
              f"{path}: face binding resolution")
        refs = [{"list": expected["sitelist"]["path"].removeprefix(SCENE_PREFIX), "ordinal": line - 1}
                for line in expected["sitelist_lines_1based"]]
        check(mesh["site_references"] == refs, f"{path}: list references")
    check(meshes.keys() == original_paths and not world["errors"]
          and len(world["sites"]) == frozen["sitelist_count"]
          and sum(map(len, world["sites"].values())) == frozen["physical_sitelist_request_rows"]
          and world["unavailable_references"] ==
          [row["requested_path"].removeprefix(SCENE_PREFIX) for row in frozen["sitelist_requests_missing_members"]],
          "complete archive mesh and list coverage")
    return {"passed": True, "meshes": len(meshes), "sitelists": len(world["sites"]),
            "named_meshes": sum(bool(mesh["site_references"]) for mesh in meshes.values()),
            "meshes_with_logic": sum(bool(mesh["records"]) for mesh in meshes.values()),
            "named_meshes_with_logic": sum(bool(mesh["records"] and mesh["site_references"]) for mesh in meshes.values()),
            "records": sum(len(mesh["records"]) for mesh in meshes.values()), "default_mesh_requests": startup_counts,
            "invalid_bindings": sum(len(mesh["invalid_bindings"]) for mesh in meshes.values()),
            "repeated_faces": sum(len(mesh["repeated_faces"]) for mesh in meshes.values())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world", type=Path)
    parser.add_argument("trade", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(json.loads(args.world.read_text(encoding="utf-8-sig")),
                            json.loads(args.trade.read_text(encoding="utf-8-sig"))), indent=2))
