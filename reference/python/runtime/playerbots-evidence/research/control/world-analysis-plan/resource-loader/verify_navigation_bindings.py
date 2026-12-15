"""Verify configured scene bindings and missing-member reporting from archive witnesses."""

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_scenes import ENTRIES, make_configured_archive
from verify_resource_app import CATALOG, ISOLATED_PYTHON, WORLD, build_release, check


REFERENCE = CATALOG.parent / "scene-navigation-cross-reference/reference.json"


def remove_fixture_member(source, output, omitted):
    removed = False
    with tarfile.open(source, "r|gz") as original, tarfile.open(output, "w:gz", compresslevel=1) as reduced:
        for member in original:
            if member.name == omitted:
                removed = True
                continue
            with original.extractfile(member) as stream:
                reduced.addfile(member, stream)
    check(removed, "omitted DNM not found in data fixture")


def compare(result, witness):
    check((result["scene_id"], result["directory"], result["configuration"]) ==
          (witness["scene_id"], witness["directory"], ENTRIES[witness["role"]]), "configured scene selection")
    for record in result["resource_reads"]:
        expected = witness["source_members"][record["path"]]
        check(record["state"] == "loaded" and all(record["source"][key] == expected[key]
                                                  for key in ("size_bytes", "sha256")), record["path"])
    for site, expected in zip(result["sites"], witness["sitelist_meshes"], strict=True):
        check(site["mesh_id"] == expected["token"] and site["mesh_key_hex"] == expected["mesh_key_hex"]
              and site["raw_line"].split(maxsplit=1)[1] == expected["second_field_raw"], "site and local mesh key")
    rows = result["relations"]
    check(len(rows) == witness["directed_records"], "raw directed records")
    counts = Counter()
    for row in rows:
        source, target = row["from"], row["to"]
        check(source["state"] == target["state"] == "resolved", "resolved relationship endpoints")
        if source["kind"] == "triangle":
            check(source["canonical_face_id_hex"] == source["area_id_hex"] and source["face_in_link_list"]
                  and target["kind"] == "rectangle" and target["node_state"] == 2, "triangle and rectangle link")
            counts[source["mesh_key_hex"]] += 1
    check(counts == witness["reciprocal_pairs_by_mesh_key"], "resolved source meshes")
    for sample in witness["first_pair_by_mesh_key"].values():
        a = rows[sample["triangle_to_rectangle"]["row_index"]]
        b = rows[sample["rectangle_to_triangle"]["row_index"]]
        check(a["byte_offset"] == sample["triangle_to_rectangle"]["byte_offset"]
              and b["byte_offset"] == sample["rectangle_to_triangle"]["byte_offset"]
              and a["from"] == b["to"] and a["to"] == b["from"], "raw reciprocal direction")
        face, drt = a["from"], a["to"]
        check((face["area_id_hex"], face["member"], face["face_index"], face["link_byte_offset"]) ==
              (sample["triangle_to_rectangle"]["from_hex"], sample["mesh_path"],
               sample["face_index"], sample["dnm_links_byte_offset"]), "triangle source")
        expected = sample["drt"]
        check((drt["index"], drt["node_state"]) == (expected["row_index"], expected["state"])
              and all(drt[key] == expected[key] for key in ("area_id_hex", "byte_offset", "xz", "width", "trailing_byte")),
              "rectangle source")


def verify(source):
    reference = json.loads(REFERENCE.read_bytes())
    scenes = reference["scenes"]
    preload = [{"scene_id": scene["scene_id"], "scene_folder": scene["directory"],
                "dnm_request_order": [Path(site["path"]).name for site in scene["sitelist_meshes"]]} for scene in scenes]
    with tempfile.TemporaryDirectory(prefix="scene-relations-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None)
        package = build_release(release, root / "second.pyz")

        def run(input_path, scene, operation="scene-relation-bindings"):
            command = [*ISOLATED_PYTHON, "-X", "utf8", release.name, input_path.name, operation,
                       str(scene["scene_id"]), "--from-config", "--service", scene["role"]]
            return subprocess.run(command, cwd=root, capture_output=True, timeout=120)

        results = {}
        for scene in scenes:
            result = run(archive, scene)
            check(result.returncode == 0, result.stderr.decode("utf-8", errors="replace"))
            report = json.loads(result.stdout)
            compare(report, scene)
            results[scene["scene_id"]] = report

        omission = reference["missing_member_projection_case"]
        scene, = [row for row in scenes if row["scene_id"] == omission["scene_id"]]
        path = omission["omit_only_from_resolution"]
        reduced = root / "missing-mesh.tar.gz"
        remove_fixture_member(archive, reduced, WORLD + f"resource/scn/{scene['directory']}/{path}")
        result = run(reduced, scene)
        check(result.returncode == 0, result.stderr.decode("utf-8", errors="replace"))
        missing = json.loads(result.stdout)
        check(len(missing["relations"]) == omission["raw_directed_records"], "raw records lost on missing mesh")
        unresolved = [row for row in missing["relations"] if any(
            row[side]["state"] == "mesh_unavailable" and row[side]["member"] == path for side in ("from", "to"))]
        check(len(unresolved) == omission["unresolved_directed_records"], "unresolved directions from omitted mesh")
        check(any(row["path"] == path and row["state"] == "missing_component" for row in missing["resource_reads"]),
              "missing source read receipt")
        original_path = run(reduced, scene, "scene-resource-report")
        check(original_path.returncode == 2 and path.encode("ascii") in original_path.stderr,
              "complete startup loading should still surface the missing mesh")
    return {"scope": "offline_scene_relation_acceptance", "input_members": count, "release": package,
            "scenes": results, "missing_mesh": missing}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive), ensure_ascii=False, indent=2))
