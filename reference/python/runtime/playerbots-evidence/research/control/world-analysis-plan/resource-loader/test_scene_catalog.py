"""Run with python -m unittest discover -s <resource-loader> -p test_scene_catalog.py."""

import os
import struct
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

from resource_mount import MountedResource, WorldResources
from scene_catalog import MissingSceneComponent, SceneCatalog
from world_data import TableSet


INDEX = b"header\nScenes\t123\tscn/scn_info\t1\t1\t0\t1*0*4*0\n"
HEIGHT = struct.pack("<I", 100) + b"".join(
    struct.pack("<III", x, z, 0) for x in range(16) for z in range(16)
)


class FixtureResources:
    def __init__(self, rows):
        self.files = {
            ("mb", "index_list.txt"): INDEX,
            ("mb", "scn/scn_info.txt"): ("dir\tid\tunused\ttype\n" + rows).encode("ascii"),
        }
        self.reads = []

    def read(self, namespace, path):
        self.reads.append((namespace, path))
        try:
            data = self.files[namespace, path]
        except KeyError as exc:
            raise FileNotFoundError(path) from exc
        return MountedResource(namespace, path, data, "disk", f"{namespace}/{path}")

    def names(self, namespace):
        return tuple(sorted(path for ns, path in self.files if ns == namespace))


class SceneCatalogTests(unittest.TestCase):
    def test_catalog_reuses_manager_and_filters_without_scene_io(self):
        resources = FixtureResources("MapB\t11\t\t33\nMapA\t3\t\t39\nMapB\t7\t\t1\n")
        manager = TableSet.load(resources, "mb", [123]).manager
        resources.reads.clear()
        catalog = SceneCatalog(resources, manager)
        self.assertEqual([e.scene_id for e in catalog.preload_candidates()], [11, 7])
        self.assertEqual(catalog.lookup(3).directory, "MapA")
        self.assertEqual(resources.reads, [])
        with self.assertRaisesRegex(KeyError, "unknown scene ID 4"):
            catalog.load(4)
        for value in ("3", True, 3.0):
            with self.subTest(value=value), self.assertRaises(TypeError):
                catalog.lookup(value)

    def test_exact_spelling_cache_and_retry(self):
        resources = FixtureResources("MapA\t3\t\t39\n")
        resources.files["scn", "mapa/mark.xml"] = b"<Root/>"
        catalog = SceneCatalog(resources)
        with self.assertRaisesRegex(FileNotFoundError, r"scene 3: resource/scn/MapA/mark\.xml"):
            catalog.load(3)
        resources.files["scn", "MapA/mark.xml"] = b"<Root><Mark/></Root>"
        with self.assertRaisesRegex(FileNotFoundError, r"MapA/area/height\.float"):
            catalog.load(3)
        resources.files["scn", "MapA/area/height.float"] = b"broken"
        with self.assertRaisesRegex(ValueError, r"MapA/area/height\.float"):
            catalog.load(3)
        resources.files["scn", "MapA/area/height.float"] = HEIGHT
        scene = catalog.load(3)
        self.assertIsNotNone(scene.mark.find("Mark"))
        self.assertEqual(len(scene.terrain.tiles), 0)
        resources.reads.clear()
        self.assertIs(scene, catalog.load(3))
        self.assertEqual(resources.reads, [])

    def test_invalid_scene_rows(self):
        for rows in ("../outside\t1\t\t1\n", "map\t1\t\tNaN\n",
                     "map\tbad\t\t1\n", "map\t1\t\t1\nother\t1\t\t33\n"):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                SceneCatalog(FixtureResources(rows))

    def test_navigation_stops_at_missing_listed_mesh_and_can_retry(self):
        from test_scene_resources import mesh_fixture

        resources = FixtureResources("Map\t3\t\t39\n")
        area = "Map/area/"
        resources.files.update({
            ("scn", area + "height.float"): HEIGHT,
            ("scn", area + "recttree.drt"): b"drt" + struct.pack("<QHHHBB", 1 << 63, 0, 0, 4096, 2, 0),
            ("scn", area + "sitelist.txt"): b"00002 pos[1,2]\n00001 pos[2,3]\n-1 2\n",
            ("scn", area + "00002.dnm"): mesh_fixture(reverse=0),
            ("scn", area + "00003.dnm"): b"unlisted invalid bytes",
            ("scn", area + "relation.dar"): b"dar",
        })
        catalog = SceneCatalog(resources)
        resources.reads.clear()
        attempts = []
        with self.assertRaises(MissingSceneComponent) as missing:
            catalog.load_navigation(3, attempts=attempts)
        self.assertEqual(missing.exception.path, "area/00001.dnm")
        self.assertEqual([path.removeprefix(area) for _, path in resources.reads],
                         ["height.float", "recttree.drt", "sitelist.txt", "00002.dnm", "00001.dnm"])
        self.assertEqual([entry["path"] for entry in attempts], [
            "area/height.float", "area/recttree.drt", "area/sitelist.txt", "area/00002.dnm", "area/00001.dnm",
        ])
        self.assertEqual(attempts[-1], {"path": "area/00001.dnm", "status": "missing_component"})
        self.assertEqual(attempts[0]["source"]["size_bytes"], len(HEIGHT))
        resources.files["scn", area + "00001.dnm"] = b"dnm"
        resources.reads.clear()
        with self.assertRaisesRegex(ValueError, r"area/00001\.dnm"):
            catalog.load_navigation(3)
        self.assertEqual(resources.reads, [("scn", area + "00001.dnm")])
        resources.files["scn", area + "00001.dnm"] = mesh_fixture(reverse=0)
        loaded = catalog.load_navigation(3)
        self.assertEqual(loaded.unreferenced_meshes, ("area/00003.dnm",))
        self.assertEqual(loaded.requests[-3:], ("area/00002.dnm", "area/00001.dnm", "area/relation.dar"))

    def test_directory_aliases_share_members_and_keep_separate_scene_ids(self):
        resources = FixtureResources("Map\t1\t\t1\nMap\t2\t\t2\n")
        resources.files.update({
            ("scn", "Map/mark.xml"): b"<Root/>",
            ("scn", "Map/area/height.float"): HEIGHT,
            ("scn", "Map/custom.bin"): b"arbitrary file",
            ("scn", "MapExtra/other.bin"): b"another map",
        })
        catalog = SceneCatalog(resources)
        resources.reads.clear()
        self.assertEqual(catalog.members(1), ("area/height.float", "custom.bin", "mark.xml"))
        self.assertEqual(catalog.members("Map"), catalog.members(2))
        self.assertEqual(catalog.members("MapExtra"), ("other.bin",))
        self.assertEqual(catalog.component_status(1, "height"), "available")
        self.assertEqual(catalog.component_status(1, "MARK.XML"), "missing_component")
        self.assertEqual(catalog.component_status("map", "mark"), "missing_directory")
        self.assertEqual(resources.reads, [])
        with self.assertRaises(ValueError):
            catalog.load_component("Map", "../MapExtra/other.bin")

        mark = catalog.load_component("Map", "mark")
        first, second = catalog.load(1), catalog.load(2)
        self.assertEqual((first.entry.scene_id, second.entry.scene_id), (1, 2))
        self.assertIs(first.mark, mark)
        self.assertIs(second.mark, catalog.load_component(2, "mark.xml"))
        self.assertIs(first.mark, second.mark)
        self.assertIs(first.terrain, second.terrain)
        self.assertEqual(catalog.load_component(1, "custom.bin"), b"arbitrary file")
        self.assertEqual(resources.reads, [("scn", "Map/mark.xml"), ("scn", "Map/area/height.float"),
                                           ("scn", "Map/custom.bin")])


def archive_path():
    override = os.environ.get("XUNXIAN_TEST_ARCHIVE")
    if override:
        return Path(override)
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "服务端" / "xunxian.tar.gz"
        if candidate.is_file():
            return candidate
    return None


class SnapshotSceneTests(unittest.TestCase):
    def test_snapshot_table_ids_and_scene_assets(self):
        archive = archive_path()
        if archive is None:
            self.skipTest("set XUNXIAN_TEST_ARCHIVE to the inventoried xunxian.tar.gz")
        with WorldResources(archive, ("mb", "scn")) as resources:
            catalog = SceneCatalog(resources)
            self.assertEqual(len(catalog.entries), 389)
            self.assertEqual(len({e.directory for e in catalog.entries.values()}), 214)
            candidates = catalog.preload_candidates()
            self.assertEqual(Counter(e.scene_type for e in candidates), {1: 17, 33: 10})
            names = set(resources.names("scn"))
            complete_ids = {
                entry.scene_id for entry in catalog.entries.values()
                if {f"{entry.directory}/mark.xml", f"{entry.directory}/area/height.float"} <= names
            }
            self.assertEqual(len(complete_ids), 372)
            self.assertTrue(all(e.scene_id in complete_ids for e in candidates))
            for scene_id, directory, scene_type, elements, tiles in (
                (1, "qy_zhongyuan", 1, 188777, 150), (458, "fb_100ren", 39, 2963, 12)
            ):
                with self.subTest(scene_id=scene_id):
                    scene = catalog.load(scene_id)
                    self.assertEqual((scene.entry.directory, scene.entry.scene_type), (directory, scene_type))
                    self.assertEqual(scene.mark.tag, "Root")
                    self.assertIsNotNone(scene.mark.find("Mark"))
                    self.assertEqual(sum(1 for _ in scene.mark.iter()), elements)
                    self.assertEqual(len(scene.terrain.tiles), tiles)
                    self.assertIs(scene, catalog.load(scene_id))
            with patch.object(resources, "read", wraps=resources.read) as trace:
                loaded_navigation = catalog.load_navigation(80)
            self.assertEqual([call.args[1] for call in trace.call_args_list],
                             [f"fb_xiaosangcun/{path}" for path in loaded_navigation.requests])
            self.assertEqual(len(loaded_navigation.requests), 12)
            self.assertIn("area/09043.dnm", loaded_navigation.unreferenced_meshes)
            mesh = loaded_navigation.components["area/09051.dnm"]
            self.assertEqual((len(mesh["vertices"]), len(mesh["faces"])), (649, 705))
            with patch.object(resources, "read", wraps=resources.read) as trace:
                with self.assertRaises(MissingSceneComponent) as missing_terrain:
                    catalog.load_navigation(96)
            self.assertEqual(missing_terrain.exception.path, "area/height.float")
            trace.assert_called_once_with("scn", "fb_tianjie03a/area/height.float")
            self.assertEqual(catalog.component_status(419, "mark"), "missing_directory")
            self.assertEqual(catalog.members(419), ())
            with self.assertRaisesRegex(MissingSceneComponent, r"duikangceshi/mark\.xml") as missing:
                catalog.load(419)
            self.assertEqual((missing.exception.reason, missing.exception.directory, missing.exception.path),
                             ("missing_directory", "duikangceshi", "mark.xml"))
            self.assertEqual(catalog.component_status(96, "height"), "missing_component")
            with self.assertRaisesRegex(MissingSceneComponent, r"fb_tianjie03a/area/height\.float") as missing:
                catalog.load(96)
            self.assertEqual(missing.exception.reason, "missing_component")
            members = catalog.members(96)
            self.assertEqual(len(members), 20)
            drt = catalog.load_component(96, "drt")
            self.assertEqual(len(drt.nodes), 874)
            self.assertEqual(len(catalog.load_component(96, "dar").edges), 0)
            self.assertEqual(catalog.load_component(96, "sitelist")["kind"], "site_list")
            meshes = [p for p in members if p.endswith(".dnm")]
            self.assertEqual([len(catalog.load_component(96, p)["faces"]) for p in meshes], [106, 76, 78])
            shared = catalog.load_component(456, "mark")
        # The closed mount cannot supply any new bytes. Both ID and directory
        # lookups still reach the same resident objects and filename inventory.
        self.assertIs(catalog.load_component(550, "mark.xml"), shared)
        self.assertIs(catalog.load_component("fb_tianjie03a", "area/recttree.drt"), drt)
        self.assertEqual(catalog.members(96), members)
        self.assertEqual(catalog.component_status(96, "height"), "missing_component")
        summary = loaded_navigation.summary()
        self.assertEqual(summary["components"]["area/recttree.drt"]["nodes"], 11359)
        self.assertEqual(summary["components"]["area/relation.dar"]["directed_edges"], 48)
        self.assertIs(catalog.load_component(458, "mark"), catalog.load(458).mark)
        with self.assertRaises(RuntimeError):
            catalog.load_component(96, "sky.xml")


if __name__ == "__main__":
    unittest.main()
