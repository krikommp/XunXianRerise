"""Small layout tests and an optional acceptance scan against the real archive."""

from array import array
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path
import struct
import sys
import tarfile
import unittest

from scene_resources import describe_scene_resource, dnm_door_records, dnm_face_logic, load_scene_resource, parse_scene_resource


def compare_legacy_mesh(raw):
    from dnm_mesh import DnmMesh
    old = DnmMesh(raw)
    mesh = load_scene_resource("mesh.dnm", raw)
    return (mesh["links"] == list(old.links)
            and all(mesh[key] == getattr(old, key) for key in ("vertices", "faces", "neighbors", "bounds")))


def mesh_fixture(reverse, with_extension=True):
    absent = 0xFFFFFFFF
    header = struct.pack("<HHIIIII", 1, 1, 4, 2, 1, with_extension, with_extension)
    points = struct.pack("<12f", 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, -1)
    faces = struct.pack("<6I", 0, 1, 2, 1, 0, 3)
    neighbors = struct.pack("<6I", 1, absent, absent, reverse, absent, absent)
    payload = b"dnm" + header + b"\0\0" + points + faces + neighbors + struct.pack("<4f", 0, -1, 1, 1)
    if with_extension:
        gate = struct.pack("<I", 4) + b"gate"
        payload += struct.pack("<I", 1) + gate + struct.pack("<I", 0) + gate + struct.pack("<II", 0, 1)
    return payload


class SceneTests(unittest.TestCase):
    def test_mesh_extension_and_neighbors(self):
        raw = mesh_fixture(reverse=0)
        mesh = load_scene_resource("foo.dnm", raw)
        self.assertEqual((mesh["logic"], mesh["doors"]), ([(1, b"gate", b"")], [(b"gate", 0, 1)]))
        self.assertEqual(parse_scene_resource("foo.dnm", raw)["status"], "parsed")
        raw = mesh_fixture(reverse=0xFFFFFFFF)
        self.assertEqual(load_scene_resource("foo.dnm", raw)["nonreciprocal_edges"], [(0, 1)])
        self.assertEqual(parse_scene_resource("foo.dnm", raw)["status"], "partial")
        for invalid in (raw[:-1], raw + b"?", mesh_fixture(reverse=2), b"DNM"):
            with self.assertRaises(ValueError):
                load_scene_resource("foo.dnm", invalid)

    def test_mesh_base_matches_prior_reader(self):
        raw = mesh_fixture(reverse=0, with_extension=False)
        self.assertTrue(compare_legacy_mesh(raw))

    def test_mesh_logic_keeps_earlier_binding_and_marks_invalid_face(self):
        mesh = load_scene_resource("foo.dnm", mesh_fixture(reverse=0))
        first, = mesh["logic_offsets"]
        mesh["logic"].extend([(1, b"next", b"\xff"), (2, b"bad", b"")])
        mesh["logic_offsets"].extend([first + 16, first + 33])
        query = dnm_face_logic(mesh, 1)
        self.assertEqual([row["offset"] for row in query["records"]], [first, first + 16])
        self.assertEqual(query["active_record"]["first_hex"], "6e657874")
        self.assertEqual(query["active_record"]["second_hex"], "ff")
        self.assertEqual(query["invalid_bindings"], [{"record_index": 2, "offset": first + 33, "face_index": 2}])
        self.assertIsNone(dnm_face_logic(mesh, 0)["active_record"])
        with self.assertRaises(ValueError):
            dnm_face_logic(mesh, 2)

    def test_archived_door_records_preserve_raw_slots_and_unresolved_endpoints(self):
        mesh = load_scene_resource("foo.dnm", mesh_fixture(reverse=0xffffffff))
        mesh["doors"].extend([(b"\xff", 1, 40), (b"same", 1, 1)])
        original, invalid, same_face = dnm_door_records(mesh)
        self.assertEqual((original["name"], original["shared_vertex_indices"], original["slots"]),
                         ("gate", [0, 1], [{"face": 0, "slot": 0, "raw_target": 1, "state": "points_to_peer"},
                                           {"face": 1, "slot": 0, "raw_target": 0xffffffff, "state": "empty"}]))
        self.assertEqual((invalid["name"], invalid["label_hex"], invalid["pair_state"], invalid["slots"]),
                         (None, "ff", "face_out_of_range", []))
        self.assertEqual((same_face["pair_state"], same_face["slots"]), ("shared_edge_missing", []))

    def test_rect_state_and_trailing_byte(self):
        def record(state):
            return b"drt" + struct.pack("<QHHHBB", 1 << 63, 0, 0, 4096, state, 0xCD)
        tree = load_scene_resource("map/recttree.drt", record(2))
        self.assertEqual(tree.area_of(42, 41).state, 2)
        self.assertEqual(tree.serialized_trailing_bytes, b"\xcd")
        with self.assertRaises(ValueError):
            load_scene_resource("map/recttree.drt", record(4))

    def test_surface_geometry_boundaries(self):
        box = struct.pack("<6f", -1, -2, -3, 1, 2, 3)
        size = struct.pack("<II", 3, 1)
        for name, header, stride in (("RoadData01.byte", box + size + box, 44),
                                     ("beaches.byte", box + size, 24)):
            raw = struct.pack("<I", 1) + header + bytes(3 * stride) + struct.pack("<3H", 0, 1, 2)
            obj = load_scene_resource(name, raw)
            batch, = obj["batch_layouts"]
            self.assertEqual(batch["vertex_start"] + 3 * stride, batch["index_start"])
            self.assertEqual(struct.unpack_from("<3H", obj["payload"], batch["index_start"]), (0, 1, 2))
            self.assertNotIn("payload", parse_scene_resource(name, raw))
            for bad in (raw + b"?", raw[:-1], raw[:-2] + b"\x03\0"):
                with self.assertRaises(ValueError):
                    load_scene_resource(name, bad)

    def test_layers_and_opaque(self):
        raw = struct.pack("<I", 9) + bytes(2 * 65536)
        alpha = load_scene_resource("bits_alpha.byte", raw)
        self.assertEqual(alpha["set_bits"], [0, 3])
        self.assertEqual(len(alpha["payload"]), 2 * 65536)
        with self.assertRaises(ValueError):
            load_scene_resource("bits_alpha.byte", raw[:-1])
        self.assertEqual(load_scene_resource("Grass2.BYTE", b"")["records"], 0)
        self.assertEqual(load_scene_resource("dummy.rcu", b"N\0")["text"], "N")
        with self.assertRaises(ValueError):
            load_scene_resource("dummy.rcu", b"N")
        self.assertIs(load_scene_resource("unknown.byte", raw), raw)
        self.assertEqual(parse_scene_resource("unknown.byte", raw)["status"], "raw")

    def test_terrain_vertex_height_grid(self):
        raw = b"".join(struct.pack("<f20s", 100 * x + z, b"unused") for x in range(33) for z in range(33))
        vertices = load_scene_resource("map/(2,3)/vtx33.byte", raw)
        self.assertEqual(vertices["heights"][2][3], 203)
        self.assertEqual(vertices["heights"][32][32], 3232)
        self.assertEqual(vertices["payload"], raw)
        summary = describe_scene_resource(vertices)
        self.assertNotIn("heights", summary)
        self.assertEqual((summary["status"], summary["grid_width"], summary["grid_step"], summary["height_range"]),
                         ("partial", 33, 8, [0, 3232]))
        for bad in (raw[:-1], struct.pack("<f", float("nan")) + raw[4:]):
            with self.assertRaises(ValueError):
                load_scene_resource("vtx33.byte", bad)

    def test_describe_preloaded_resources(self):
        for path, raw in (("unknown.byte", b"abc"), ("mesh.dnm", mesh_fixture(0)),
                          ("scene.xml", b"<root/>"), ("area/relation.dar", b"dar")):
            loaded = load_scene_resource(path, raw)
            self.assertEqual(describe_scene_resource(loaded), parse_scene_resource(path, raw))
        self.assertEqual(describe_scene_resource(b"abc")["length"], 3)

    def test_sitelist_and_xml(self):
        raw = b"00000a pos[-1,12]\r\n00f STAIRS\r\n-1 10\n"
        obj = load_scene_resource("sitelist.txt", raw)
        self.assertEqual(obj["sites"], [{"id": "00000a", "xz": [-1, 12]}, {"id": "00f", "name": "STAIRS"}])
        self.assertEqual(obj["trailer"], 10)
        for bad in (raw + b"aa extra\n", b"a pos[1,]\n-1 0", b"0 place\n"):
            with self.assertRaises(ValueError):
                load_scene_resource("sitelist.txt", bad)
        self.assertEqual(load_scene_resource("x.xml", b'<scene><unit id="1"/></scene>').find("unit").get("id"), "1")
        with self.assertRaises(ValueError):
            load_scene_resource("x.xml", b"<scene>")


def compare_terrain_vertex_grids(vertices, terrain):
    """Compare each tile's 32² interior records to a second serialized representation."""
    check = unittest.TestCase()
    obs = Counter()
    check.assertFalse(terrain.keys() - vertices.keys())
    maximum = maximum_border = 0
    border_mismatches = set()
    for (scene, tx, tz), values in vertices.items():
        tile = terrain.get((scene, tx, tz))
        if tile is not None:
            obs["paired_tiles"] += 1
            for x in range(32):
                for z in range(32):
                    height = tile[x * 32 + z]
                    error = abs(values[x * 33 + z] - height)
                    maximum = max(maximum, error)
                    obs["paired_interior"] += 1
                    obs["inside_tolerance"] += error <= 0.0201
                    obs["swapped_axes_inside_tolerance"] += abs(values[z * 33 + x] - height) <= 0.0201
        # The last row/column is outside this height.float tile and may have no neighbor.
        for x, z in ([(32, j) for j in range(33)] + [(i, 32) for i in range(32)]):
            dx, i = divmod(x, 32)
            dz, j = divmod(z, 32)
            adjacent = terrain.get((scene, tx + dx, tz + dz))
            if adjacent is None:
                obs["missing_border_samples"] += 1
                continue
            obs["paired_border"] += 1
            error = abs(values[x * 33 + z] - adjacent[i * 32 + j])
            if error > 0.0201:
                border_mismatches.add(scene)
                obs["border_outside_tolerance"] += 1
            maximum_border = max(maximum_border, error)
    obs["unpaired_vertex_tiles"] = len(vertices.keys() - terrain.keys())
    check.assertEqual(obs, {"paired_tiles": 1284, "unpaired_vertex_tiles": 146,
                            "paired_interior": 1314816, "inside_tolerance": 1314816,
                            "swapped_axes_inside_tolerance": 336035, "paired_border": 54557,
                            "missing_border_samples": 38393, "border_outside_tolerance": 545})
    check.assertEqual((maximum, maximum_border), (0.0200042724609375, 127))
    check.assertEqual(border_mismatches, {"qy_beifang", "fb_tthzhenyaota", "fb_dipo", "fb_zzdt02"})
    return {**obs, "max_error": maximum, "max_border_error": maximum_border}


def verify_archive(archive_path):
    """Check the committed unpacked-file manifest and independent XML counterparts."""
    catalog = Path(__file__).resolve().parents[2] / "server-resource-catalog/archive-resources.tsv"
    with catalog.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.reader(stream, delimiter="\t")
        expected = {row[0]: (int(row[1]), row[2], row[3]) for row in rows if row[0].startswith("resource/scn/")}
    pairs = {
        "fb_menpai/area/recttree.drt", "fb_menpai/area_xml/recttree.xml",
        "qy_zhongyuan/area/relation.dar", "qy_zhongyuan/area_xml/relation.xml",
        "fb_xfz01/area/03012.dnm", "fb_xfz01/area_xml/03012.xml",
        "fb_hunpojie02/area/01010.dnm", "fb_hunpojie02/area_xml/01010.xml",
    }
    samples = {}
    vertex_grids, terrain_grids = {}, {}
    counts, kinds, observations = Counter(), Counter(), Counter()
    with tarfile.open(archive_path, "r|gz") as archive:
        for member in archive:
            _, marker, path = member.name.partition("/TTYGZS/")
            if not marker or not member.isfile() or not path.startswith("resource/scn/"):
                continue
            with archive.extractfile(member) as stream:
                raw = stream.read()
            size, digest, original_kind = expected.pop(path)
            if (len(raw), hashlib.sha256(raw).hexdigest()) != (size, digest):
                raise AssertionError(f"catalog differs for {path}")
            relative = path.removeprefix("resource/scn/")
            loaded = load_scene_resource(relative, raw)
            if relative in pairs:
                samples[relative] = loaded
            summary = describe_scene_resource(loaded)
            json.dumps(summary, allow_nan=False)
            counts[summary["status"]] += 1
            kinds[summary["kind"]] += 1
            if summary["kind"] == "dnm":
                if original_kind == "DNM 已解析":
                    if not compare_legacy_mesh(raw):
                        raise AssertionError(f"legacy mesh read differs for {relative}")
                    observations["meshes_matching_legacy_reader"] += 1
                observations["meshes_with_extensions"] += bool(summary["logic_records"] or summary["doors"])
                observations["nonreciprocal_edges"] += summary["nonreciprocal_edges"]
                observations["meshes_with_asymmetry"] += bool(summary["nonreciprocal_edges"])
                observations["logic_records"] += summary["logic_records"]
                observations["doors"] += summary["doors"]
            if summary["kind"] == "drt":
                observations["trees_with_nonzero_trailing"] += bool(summary["nonzero_trailing_bytes"])
            if summary["kind"] == "vtx33.byte":
                scene, coord, _ = relative.split("/")
                tx, tz = map(int, coord[1:-1].split(","))
                vertex_grids[scene, tx, tz] = array("f", (v for row in loaded["heights"] for v in row))
            if summary["kind"] == "terrain_height":
                scene = relative.split("/")[0]
                for tx, tz in loaded.tiles:
                    terrain_grids[scene, tx, tz] = array("f", (
                        loaded.sample(tx * 256 + x, tz * 256 + z)
                        for x in range(0, 256, 8) for z in range(0, 256, 8)))
            if summary["kind"] in ("beach_mesh", "road_mesh"):
                for group in loaded["batch_layouts"]:
                    start, stride = group["vertex_start"], group["vertex_stride"]
                    points = [struct.unpack_from("<3f", raw, start + i * stride)
                              for i in range(group["vertices"])]
                    bounds = tuple(f(axis) for f in (min, max) for axis in zip(*points))
                    if group["bounds"] != bounds:
                        raise AssertionError(f"vertex bounds differ for {relative}")
                    observations[summary["kind"] + "_bounds"] += 1
    check = unittest.TestCase()
    check.assertFalse(expected, "archive lacks catalogued scene files")
    check.assertEqual(set(samples), pairs)
    check.assertEqual(counts, {"parsed": 10972, "partial": 8013})
    check.assertEqual(observations, {"meshes_with_extensions": 89, "meshes_with_asymmetry": 8,
                                     "nonreciprocal_edges": 39, "logic_records": 264,
                                     "doors": 132, "trees_with_nonzero_trailing": 62,
                                     "beach_mesh_bounds": 502, "road_mesh_bounds": 145,
                                     "meshes_matching_legacy_reader": 988})

    tree = samples["fb_menpai/area/recttree.drt"]
    nodes = [(n.area_id, n.x, n.z, n.width, n.state) for n in tree.nodes]
    xml = samples["fb_menpai/area_xml/recttree.xml"]
    check.assertEqual(len(nodes), 87)
    check.assertEqual(nodes, [(int(n.get("ID"), 16), *[int(n.get(k)) for k in ("X", "Z", "PATCH", "STATE")]) for n in xml])
    edges = samples["qy_zhongyuan/area/relation.dar"].edges
    xml = samples["qy_zhongyuan/area_xml/relation.xml"]
    check.assertEqual(len(edges), 1840)
    check.assertEqual(edges, {(int(n.get("b"), 16), int(n.get("e"), 16)) for n in xml})
    mesh = samples["fb_xfz01/area/03012.dnm"]
    xml = samples["fb_xfz01/area_xml/03012.xml"]
    check.assertEqual(mesh["faces"], [tuple(int(n.get(k)) for k in ("p0", "p1", "p2")) for n in xml.find("Index")])
    check.assertEqual(len(mesh["vertices"]), len(xml.find("Vertex")))
    for v, n in zip(mesh["vertices"], xml.find("Vertex")):
        for x, y in zip(v, n.get("xyz").split(), strict=True):
            check.assertAlmostEqual(x, float(y), delta=1e-6)
    mesh = samples["fb_hunpojie02/area/01010.dnm"]
    xml = samples["fb_hunpojie02/area_xml/01010.xml"]
    check.assertEqual((len(mesh["vertices"]), len(mesh["faces"])), (238, 294))
    check.assertEqual((len(xml.find("Vertex")), len(xml.find("Index"))), (214, 278))
    return {"files": sum(counts.values()), "status": counts, "kinds": kinds, "observations": observations,
            "terrain_vertex_comparison": compare_terrain_vertex_grids(vertex_grids, terrain_grids)}


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--archive":
        print(json.dumps(verify_archive(sys.argv[2]), indent=2, sort_keys=True))
    else:
        unittest.main()
