"""Compare resident DNM adjacency replies with independent archive byte reads."""

import argparse
import hashlib
import json
from pathlib import Path
import struct
import sys
import tarfile
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_configured_preload import REFERENCE as ROUTES_REFERENCE
from verify_configured_resident import run_case
from verify_configured_scenes import PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import CATALOG, build_release, check


REFERENCE = CATALOG.parent / "startup-resource-closeout/reference.json"
EMPTY = 0xffffffff


def raw_meshes(archive, reference):
    wanted = {row["archive_member"]: (path, row) for path, row in reference["partial_active_members"].items()}
    result = {}
    with tarfile.open(archive, "r|gz") as source:
        for member in source:
            if member.name not in wanted:
                continue
            path, entry = wanted[member.name]
            with source.extractfile(member) as stream:
                raw = stream.read()
            check((len(raw), hashlib.sha256(raw).hexdigest()) == (entry["size_bytes"], entry["sha256"]), path)
            count_vertices, count_faces, count_links = struct.unpack_from("<III", raw, 7)
            vertex_start = 27 + 2 * count_links
            face_start = vertex_start + 12 * count_vertices
            slot_start = face_start + 12 * count_faces
            vertices = list(struct.iter_unpack("<fff", raw[vertex_start:face_start]))
            faces = list(struct.iter_unpack("<III", raw[face_start:slot_start]))
            slots = list(struct.iter_unpack("<III", raw[slot_start:slot_start + 12 * count_faces]))
            edges = [(row, peer) for row, targets in enumerate(slots) for peer in targets
                     if peer != EMPTY and row not in slots[peer]]
            check(len(edges) == entry["nonreciprocal_neighbor_references"], f"{path}: raw directed pairs")
            result[path] = (entry, vertices, faces, slots, edges)
    check(len(result) == len(wanted), "missing active mesh files")
    return result


def compare(request, meshes, reference):
    results, asymmetry, empty_slots = {}, 0, 0
    for path, (entry, vertices, faces, slots, edges) in meshes.items():
        mesh_id, scene_id = Path(path).stem, entry["scene_id"]
        samples = reference["directed_neighbor_samples"].get(path, {})
        control = samples.get("reciprocal_control")
        wanted = {face for pair in edges for face in pair}
        if control:
            wanted.update((control["from_face"], control["to_face"]))
        queried = {}
        for face in sorted(wanted):
            reply = request("mesh-adjacency", scene_id=scene_id, mesh_id=mesh_id, face_index=face)
            check(reply["ok"], f"{path} face {face}: {reply}")
            row = reply["result"]
            check((row["scene_id"], row["mesh_id"], row["face_index"], row["face_count"],
                   row["vertex_indices"], row["vertices_xyz"], row["source"]["sha256"]) ==
                  (scene_id, mesh_id, face, len(faces), list(faces[face]),
                   [list(vertices[index]) for index in faces[face]], entry["sha256"]), f"{path}: face {face}")
            for index, (actual, target) in enumerate(zip(row["neighbor_slots"], slots[face], strict=True)):
                reciprocal = [] if target == EMPTY else [j for j, peer in enumerate(slots[target]) if peer == face]
                shared = [] if target == EMPTY else sorted(set(faces[face]).intersection(faces[target]))
                edge = [faces[face][index], faces[face][(index + 1) % 3]]
                peer_slot = peer_value = None
                reverse_state = "no_target"
                if target != EMPTY:
                    # Find the peer edge by dropping the third vertex from that triangle.
                    peer_slot = next(((j + 1) % 3 for j, vertex in enumerate(faces[target])
                                      if vertex not in edge and set(faces[target]).intersection(edge) == set(edge)), None)
                    reverse_state = "shared_slot_edge_missing"
                    if peer_slot is not None:
                        peer_value = slots[target][peer_slot]
                        reverse_state = "empty" if peer_value == EMPTY else (
                            "points_back" if peer_value == face else "points_elsewhere")
                check(actual == {"slot": index, "raw_target": target,
                                 "target_face": None if target == EMPTY else target, "edge_vertex_indices": edge,
                                 "reciprocal_slots": reciprocal, "shared_vertex_indices": shared,
                                 "target_edge_slot": peer_slot, "target_edge_raw": peer_value,
                                 "reverse_edge_state": reverse_state}, f"{path}: face {face} slot {index}")
                empty_slots += target == EMPTY
            queried[face] = row
        for start, target in edges:
            check(any(slot["target_face"] == target and not slot["reciprocal_slots"]
                      for slot in queried[start]["neighbor_slots"])
                  and all(slot["target_face"] != start for slot in queried[target]["neighbor_slots"]),
                  f"{path}: synthetic reverse neighbor {target} to {start}")
        asymmetry += len(edges)
        witness = samples.get("one_way_serialized")
        if witness:
            slot = queried[witness["from_face"]]["neighbor_slots"][witness["from_slot_zero_based"]]
            check(slot["target_edge_slot"] == 0 and slot["reverse_edge_state"] == "points_elsewhere"
                  and slot["target_edge_raw"] == {1: 193, 544: 141}[scene_id],
                  f"{path}: shared target edge points to the third face")
        if control:
            slot = queried[control["from_face"]]["neighbor_slots"][control["from_slot_zero_based"]]
            check(slot["reverse_edge_state"] == "points_back"
                  and slot["target_edge_slot"] == control["to_slot_zero_based"], f"{path}: positive reciprocal control")
        results[path] = queried
    check(not request("mesh-adjacency", scene_id=1, mesh_id="03060", face_index=-1)["ok"],
          "invalid face index accepted")
    check(not request("mesh-adjacency", scene_id=1, mesh_id="ffffffff", face_index=0)["ok"],
          "unloaded mesh was queried")
    check(asymmetry == reference["routes"]["world"]["nonreciprocal_neighbor_references"],
          "combined directed pair count")
    return {"verified_nonreciprocal_pairs": asymmetry, "verified_empty_slots": empty_slots,
            "queried_faces": sum(len(rows) for rows in results.values()), "meshes": results}


def verify(source):
    reference = json.loads(REFERENCE.read_bytes())
    routes = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]
    selected = routes["world"]["scene_ids_in_table_order"]
    preload = [row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
               if row["scene_id"] in selected]
    with tempfile.TemporaryDirectory(prefix="resident-directed-mesh-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None, preload_marks=selected)
        raw = raw_meshes(archive, reference)
        package = build_release(release, root / "second.pyz")
        resident = run_case(release, archive, "world", selected, None, None,
                            after_detach=lambda request: compare(request, raw, reference))
    return {"scope": "offline_resident_directed_mesh", "input_members": count, "release": package,
            "resident": resident}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive), ensure_ascii=False, indent=2))
