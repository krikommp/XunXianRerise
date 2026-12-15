from types import SimpleNamespace
import unittest

from gateway_world_entry import encode_npc_create
from recttree_rooted import RectNode
from scene_refresh_objects import SceneRefreshObjects


class SceneRefreshObjectsTest(unittest.TestCase):
    def setUp(self):
        self.registry = SceneRefreshObjects()
        self.dispatch = {
            "refresh_kind": "still", "scene_id": 4, "area_id": 5, "refresh_key": 6,
            "records": [{"physical_line": 7, "status": "dispatch_inputs", "attempts": [{
                "arguments": {"distance": 0, "template_id": 10, "marker_alias": "mark"},
                "source_marker": {"position": [12., 2., 31.]},
                "selected_marker_ordinal": 0,
                "marker_navigation": {"status": "mesh_candidate", "marker_xyz_float32": [12., 2., 31.]},
            }]}],
        }
        rows = {
            87: {10: SimpleNamespace(cells=("", "", "", "20", "7", "30"), path="still", line=8)},
            83: {20: SimpleNamespace(cells=(), path="appearance", line=9)},
            503: {30: SimpleNamespace(cells=("", "", "gate", "0"), path="door", line=10)},
        }
        self.tables = SimpleNamespace(table=lambda table_id: SimpleNamespace(row=rows[table_id].__getitem__))

    def test_failed_space_registration_clears_scene_index_and_skips_door(self):
        result = self.registry.initialize(self.dispatch, self.tables, None, fixture_navigation_id=1, reject_space=True)
        self.assertEqual(result["state"], "space_rejected")
        self.assertEqual(result["events"], ["scene_index_added", "space_registration_rejected", "scene_index_removed"])
        self.assertEqual(self.registry.query(5), {"scene_objects": [], "spatial_objects": [], "area_objects": []})

    def test_failed_door_request_preserves_object_and_refresh_source(self):
        def missing_door(name, *, closed):
            raise LookupError(name)

        doors = SimpleNamespace(door_by_name=missing_door)
        result = self.registry.initialize(self.dispatch, self.tables, doors, fixture_navigation_id=1)
        self.assertEqual(result["state"], "initialized")
        obj = result["object"]
        self.assertEqual(obj["state"], 0)
        self.assertFalse(obj["door_initialization"]["applied"])
        self.assertEqual(obj["refresh"], {"key": 6, "line": 7, "marker_ordinal": 0})
        self.assertEqual(self.registry.query(5)["area_objects"], [obj])
        retry = self.registry.initialize(self.dispatch, self.tables, doors, fixture_navigation_id=1)
        self.assertEqual(retry["state"], "already_initialized")
        self.assertEqual(self.registry.query(5)["scene_objects"], [obj])

    def test_repeated_key_at_different_source_lines_and_multiple_attempts(self):
        doors = SimpleNamespace(door_by_name=lambda name, *, closed: {})
        row, = self.dispatch["records"]
        attempt, = row["attempts"]
        for source, index in ((row, 0), (row, 1), ({**row, "physical_line": 8}, 0)):
            initialized = self.registry.initialize_attempt(self.dispatch, source, attempt, index, self.tables, doors,
                                                           fixture_navigation_id=1)
            self.assertEqual(initialized["state"], "initialized")
        self.assertEqual([obj["refresh"]["line"] for obj in self.registry.query(5)["area_objects"]], [7, 7, 8])

    def test_triangle_npc_uses_mesh_height_and_clears_on_space_rejection(self):
        rows = {
            82: {34420: SimpleNamespace(cells=("", "", "100", "", "316", "10274"), path="npc", line=10134)},
            83: {10274: SimpleNamespace(cells=(), path="appearance", line=9031)},
            88: {316: SimpleNamespace(cells=("316", "40") + ("",) * 23 + ("0",), path="fight", line=100)},
        }
        tables = SimpleNamespace(table=lambda table_id: SimpleNamespace(row=rows[table_id].__getitem__))
        dispatch = {
            "refresh_kind": "npc", "scene_id": 451, "area_id": 3260, "refresh_key": 9,
            "records": [{"physical_line": 10, "status": "dispatch_inputs", "attempts": [{
                "arguments": {"distance": 0, "template_id": 34420, "marker_alias": "fb_maotouying"},
                "source_marker": {"position": [583.465, 46.0231, 381.192]},
                "selected_marker_ordinal": 0,
                "marker_navigation": {
                    "status": "mesh_bound",
                    "navigation_id": "0x2210000000000000",
                    "marker_xyz_float32": [583.4650268554688, 46.023101806640625, 381.1919860839844],
                    "portal_xz": [583.4650268554688, 381.1919860839844],
                    "mesh_face": {"path": "area/02010.dnm", "face_index": 0, "height": 46.0, "linked": False},
                },
            }]}],
        }
        rejected = self.registry.initialize(dispatch, tables, None, reject_space=True)
        self.assertEqual(rejected["state"], "space_rejected")
        self.assertEqual(self.registry.query(3260)["scene_objects"], [])

        initialized = self.registry.initialize(dispatch, tables, None)
        self.assertEqual(initialized["state"], "initialized")
        obj = initialized["object"]
        self.assertEqual(obj["navigation_id"], "0x2210000000000000")
        self.assertEqual(obj["navigation_source"], "archive_mesh")
        self.assertEqual(obj["ground_height"], 46.0)
        self.assertEqual(obj["npc_definition_level"], 100)
        self.assertEqual(obj["npc_level"], 40)
        self.assertEqual(obj["npc_level_source"], {"table_id": 88, "key": 316, "column": 1})
        self.assertEqual(obj["npc_initial_mana_ratio"], 0)
        packet = encode_npc_create(obj)
        self.assertEqual(packet[9:13], b"\x28\x64\x00\x00")
        self.assertEqual(self.registry.query(3260)["spatial_objects"][0]["cell"], [583, 381])

        missing_height = {
            **dispatch,
            "records": [{**dispatch["records"][0], "attempts": [{
                **dispatch["records"][0]["attempts"][0],
                "marker_navigation": {
                    **dispatch["records"][0]["attempts"][0]["marker_navigation"],
                    "mesh_face": {"path": "area/02010.dnm", "face_index": 0},
                },
            }]}],
        }
        self.assertEqual(SceneRefreshObjects().initialize(missing_height, tables, None)["state"], "mesh_height_unavailable")

    def test_positive_distance_still_registers_at_displaced_portal_xz(self):
        doors = SimpleNamespace(door_by_name=lambda name, *, closed: {})
        dispatch = {
            "refresh_kind": "still", "scene_id": 80, "area_id": 980, "refresh_key": 4,
            "records": [{"physical_line": 5, "status": "dispatch_inputs", "attempts": [{
                "arguments": {"distance": 1.0, "template_id": 10, "marker_alias": "xsc_ququ"},
                "source_marker": {"position": [2399.14, 6.958, 1411.13]},
                "selected_marker_ordinal": 1,
                "marker_navigation": {
                    "status": "rectangle_bound",
                    "navigation_id": "0xa2800000000324fa",
                    "marker_xyz_float32": [2399.139892578125, 6.9580302238464355, 1411.1300048828125],
                    "portal_xz": [2400.139892578125, 1411.1300048828125],
                    "positive_distance": {"branch": "crossed_rectangle", "angle_degrees": 90, "resolved_distance": 1.0},
                },
            }]}],
        }
        result = self.registry.initialize(dispatch, self.tables, doors)
        self.assertEqual(result["state"], "initialized")
        self.assertEqual(result["object"]["position_xz"], [2400.139892578125, 1411.1300048828125])
        self.assertEqual(self.registry.query(980)["spatial_objects"][0]["cell"], [2400, 1411])
        self.assertEqual(result["object"]["positive_distance"]["branch"], "crossed_rectangle")

    def test_occupied_npc_uses_same_rectangle_free_point_and_rejects_full_or_cross(self):
        rows = {
            82: {6110: SimpleNamespace(cells=("", "", "", "", "", "3585"), path="npc", line=4289)},
            83: {3585: SimpleNamespace(cells=(), path="appearance", line=3542)},
        }
        tables = SimpleNamespace(table=lambda table_id: SimpleNamespace(row=rows[table_id].__getitem__))
        node = RectNode(0, 0, 8, 0xA080000000000002, 1)
        tree = SimpleNamespace(root=RectNode(0, 0, 16, 0xA040000000000000, 3, [None, None, node, None]))
        # Build matching child tuple at quadrant 2: x=node.x=0, z=node.z=0
        tree.root.children = [node]
        nav = SimpleNamespace(components={
            "area/recttree.drt": tree,
            "area/sitelist.txt": {"trailer": 4},
            "area/height.float": SimpleNamespace(height=lambda x, z: round(x + z, 4)),
        })

        def make_dispatch(line, marker_xz=(2.5, 2.5)):
            return {
                "refresh_kind": "npc", "scene_id": 80, "area_id": 980, "refresh_key": line,
                "records": [{"physical_line": line, "status": "dispatch_inputs", "attempts": [{
                    "arguments": {"distance": 0, "template_id": 6110, "marker_alias": "p"},
                    "source_marker": {"position": [marker_xz[0], 1.0, marker_xz[1]]},
                    "selected_marker_ordinal": 0,
                    "marker_navigation": {
                        "status": "rectangle_bound",
                        "navigation_id": "0xa080000000000002",
                        "marker_xyz_float32": [marker_xz[0], 1.0, marker_xz[1]],
                        "portal_xz": [marker_xz[0], marker_xz[1]],
                        "terrain_height_at_portal_xz": 5.0,
                    },
                }]}],
            }

        reg = SceneRefreshObjects()
        first = reg.initialize(make_dispatch(10), tables, None, navigation_bundle=nav)
        self.assertEqual(first["state"], "initialized")
        self.assertEqual(first["object"]["position_xz"], [2.5, 2.5])

        second = reg.initialize(make_dispatch(11), tables, None, navigation_bundle=nav)
        self.assertEqual(second["state"], "initialized")
        self.assertEqual(second["object"]["position_xz"], [2.75, 2.25])
        self.assertEqual(second["object"]["ground_height"], 5.0)
        self.assertEqual(second["object"]["free_point_placement"], {
            "origin_cell": [2, 2], "selected_cell": [2, 2],
            "cell_count_before": 1, "rejected_cells": 0, "method": "same_rectangle_line",
        })

        # Fill remaining 2 slots in cell (2,2), then 5th attempt spills to first ring cell (1,1) -> (1.25, 1.25)
        self.assertEqual(reg.initialize(make_dispatch(12), tables, None, navigation_bundle=nav)["object"]["position_xz"], [2.75, 2.75])
        self.assertEqual(reg.initialize(make_dispatch(13), tables, None, navigation_bundle=nav)["object"]["position_xz"], [2.25, 2.75])
        spilled = reg.initialize(make_dispatch(14), tables, None, navigation_bundle=nav)
        self.assertEqual(spilled["state"], "initialized")
        self.assertEqual(spilled["object"]["position_xz"], [1.25, 1.25])

        # Isolated 1x1 leaf node [0,1)x[0,1): all 81 cells exhausted -> keeps origin per CServerCha::Build
        tiny_node = RectNode(0, 0, 1, 0xA080000000000002, 1)
        tiny_tree = SimpleNamespace(root=RectNode(0, 0, 2, 0xA040000000000000, 3, [tiny_node]))
        tiny_nav = SimpleNamespace(components={
            "area/recttree.drt": tiny_tree,
            "area/sitelist.txt": {"trailer": 4},
            "area/height.float": SimpleNamespace(height=lambda x, z: 1.0),
        })
        exhausted_reg = SceneRefreshObjects()
        for line in range(20, 24):
            self.assertEqual(exhausted_reg.initialize(make_dispatch(line, (0.5, 0.5)), tables, None,
                                                      navigation_bundle=tiny_nav)["state"], "initialized")
        kept = exhausted_reg.initialize(make_dispatch(24, (0.5, 0.5)), tables, None, navigation_bundle=tiny_nav)
        self.assertEqual(kept["state"], "initialized")
        self.assertEqual(kept["object"]["position_xz"], [0.5, 0.5])
        self.assertEqual(kept["object"]["navigation_id"], "0xa080000000000002")
        self.assertEqual(kept["object"]["free_point_placement"]["method"], "exhausted_keep_origin")

        # Adjacent neighbor node (0,1)x[1,2): 5th attempt crosses south boundary and updates navigation_id + ground height
        south_node = RectNode(0, 1, 1, 0xA080000000000000, 1)
        pair_tree = SimpleNamespace(root=RectNode(0, 0, 2, 0xA040000000000000, 3, [
            RectNode(0, 0, 1, 0xA080000000000002, 1), south_node,
        ]))
        pair_nav = SimpleNamespace(components={
            "area/recttree.drt": pair_tree,
            "area/sitelist.txt": {"trailer": 4},
            "area/height.float": SimpleNamespace(height=lambda x, z: round(x + 2.0 * z, 4)),
        })
        pair_reg = SceneRefreshObjects()
        for line in range(30, 34):
            self.assertEqual(pair_reg.initialize(make_dispatch(line, (0.5, 0.5)), tables, None,
                                                 navigation_bundle=pair_nav)["state"], "initialized")
        crossed = pair_reg.initialize(make_dispatch(34, (0.5, 0.5)), tables, None, navigation_bundle=pair_nav)
        self.assertEqual(crossed["state"], "initialized")
        self.assertEqual(crossed["object"]["position_xz"], [0.25, 1.25])
        self.assertEqual(crossed["object"]["navigation_id"], "0xa080000000000000")
        self.assertEqual(crossed["object"]["ground_height"], 2.75)
        self.assertEqual(crossed["object"]["free_point_placement"], {
            "origin_cell": [0, 0], "selected_cell": [0, 1],
            "cell_count_before": 0, "rejected_cells": 0, "method": "crossed_rectangle_line",
        })

        # South blocked (bit 62 set) & southeast missing -> skips blocked cells and crosses east to (1,0)
        blocked_tree = SimpleNamespace(root=RectNode(0, 0, 2, 0xA040000000000000, 3, [
            RectNode(0, 0, 1, 0xA080000000000002, 1),
            RectNode(0, 1, 1, 0xE080000000000000, 1),
            RectNode(1, 0, 1, 0xA080000000000003, 1),
        ]))
        blocked_nav = SimpleNamespace(components={
            "area/recttree.drt": blocked_tree,
            "area/sitelist.txt": {"trailer": 4},
            "area/height.float": SimpleNamespace(height=lambda x, z: round(10.0 + x + z, 4)),
        })
        skip_reg = SceneRefreshObjects()
        for line in range(40, 44):
            self.assertEqual(skip_reg.initialize(make_dispatch(line, (0.5, 0.5)), tables, None,
                                                 navigation_bundle=blocked_nav)["state"], "initialized")
        rerouted = skip_reg.initialize(make_dispatch(44, (0.5, 0.5)), tables, None, navigation_bundle=blocked_nav)
        self.assertEqual(rerouted["state"], "initialized")
        self.assertEqual(rerouted["object"]["position_xz"], [1.25, 0.25])
        self.assertEqual(rerouted["object"]["navigation_id"], "0xa080000000000003")
        self.assertEqual(rerouted["object"]["free_point_placement"]["rejected_cells"], 2)
        self.assertEqual(rerouted["object"]["free_point_placement"]["method"], "crossed_rectangle_line")
