import unittest
from types import SimpleNamespace
from unittest.mock import patch

from test_world_snapshot import WorldSnapshot
from area_query import ResidentArea
from npc_free_point import replay_npc_free_point
from recttree_rooted import RectNode
from refresh_marker_navigation import resolve_refresh_marker, test_mesh_line
from text_resources import as_refresh, load_tsv


def replay(cells, templates, points, *, candidates=None, marks=None):
    row = {"raw_fields": cells, "first_line": 2, "marker_alias": cells[7],
           "templates": {"candidates": templates}}
    joined = {"refresh_kind": "npc", "refresh_key": 1, "scene": {"id": 80}, "area": {"id": 980}, "records": [row]}
    area = SimpleNamespace(markers_xml_order=lambda alias, scene_id: points)
    snapshot = SimpleNamespace(_area=lambda scene_id: area, query=lambda *args, **kwargs: joined,
                               scenes={80: SimpleNamespace(navigation=None)})
    return WorldSnapshot.first_refresh_dispatch(snapshot, 80, 980, "npc", 1,
                                                candidates or [], marks or [])["records"][0]


class FirstRefreshDispatchTests(unittest.TestCase):
    def test_mesh_segment_requires_a_walkable_shared_edge(self):
        absent = 0xffffffff
        path = "area/06040.dnm"
        mesh = {"vertices": ((0, 0, 0), (0, 0, 4), (4, 0, 0), (4, 0, 4)),
                "faces": ((0, 1, 2), (2, 1, 3)),
                "neighbors": ((absent, 1, absent), (0, absent, absent)), "doors": ()}
        nav = SimpleNamespace(requests=(path,), components={path: mesh})
        start, end = (1, 0, 1), (3, 0, 3)
        self.assertTrue(test_mesh_line(nav, start, end))
        mesh["doors"] = ((b"door", 0, 1),)
        self.assertFalse(test_mesh_line(nav, start, end))
        mesh["doors"] = ()
        mesh["neighbors"] = ((absent, absent, absent), (absent, absent, absent))
        self.assertFalse(test_mesh_line(nav, start, end))

    def test_refresh_route_distinguishes_empty_input_and_retains_nonadjacent_duplicate_keys(self):
        path = "server/still_refresh/area.txt"
        heading = "\t别名\t角色ID\t\t\t\t数量\t基准入口点\n"
        header_only = as_refresh(path, load_tsv(heading.encode("utf-8"), "utf-8"))
        source = SimpleNamespace(main=SimpleNamespace(manager=None), other_named={}, refresh={}, errors={},
                                 named_refresh_sources={})
        area = ResidentArea(source, {})
        location = SimpleNamespace(refresh_path=path, expected_kind="still-refresh", mark_path="mark.xml")
        with patch("area_query._resolve", return_value=location), patch("area_query._join") as join:
            self.assertEqual(area.refresh_route(1, "still", scene_id=2)["status"], "missing_file")
            area._other_named[path] = load_tsv(b"", "utf-8")
            self.assertEqual(area.refresh_route(1, "still", scene_id=2)["status"], "empty_file")
            area._refresh[path] = header_only
            self.assertEqual(area.refresh_route(1, "still", scene_id=2)["status"], "header_only")
            raw = heading + "7\ta\n31\tb\n7\tc\nx\td\n"
            area._refresh[path] = as_refresh(path, load_tsv(raw.encode("utf-8"), "utf-8"))
            join.side_effect = lambda tables, location, kind, key, rows, *args: {
                "records": [{"first_line": row.first_line} for row in rows]}
            route = area.refresh_route(1, "still", scene_id=2)
            self.assertEqual([row["refresh_key"] for row in route["rows"]], [7, 31, 7, None])

    def test_explicit_zero_consumes_draw_and_empty_column_does_not(self):
        cells = ["1", "", "", "", "", "", "1", "test"]
        points = [{"node_number": 1}]
        implicit = replay(cells, [], points)["attempts"][0]
        explicit = replay(cells, [{"id": 0, "status": "row_missing"}], points, candidates=[17])["attempts"][0]
        self.assertEqual(implicit["arguments"]["template_id"], 0)
        self.assertEqual(explicit["arguments"], implicit["arguments"])
        self.assertEqual((implicit["candidate_slot"], explicit["candidate_slot"]), (None, 0))
        self.assertEqual((implicit["template_status"], explicit["template_status"]),
                         ("empty_candidate_column", "row_missing"))
        with self.assertRaisesRegex(ValueError, "missing a draw"):
            replay(cells, [{"id": 0, "status": "row_missing"}], points)
        with self.assertRaisesRegex(ValueError, "unused draws"):
            replay(cells, [], points, candidates=[17])

    def test_explicit_marker_cycle_caps_at_254_and_random_lookup_has_own_draw(self):
        cells = ["1", "", "", "", "", "", "254", "test"]
        points = [{"node_number": number} for number in range(1, 258)]
        fixed = replay(cells, [], points)["attempts"]
        self.assertEqual([attempt["selected_marker_ordinal"] for attempt in fixed], [*range(1, 254), 0])
        self.assertEqual(fixed[0]["source_marker"]["node_number"], 256)
        cells[6:9] = ["1", "test", "1"]
        random, = replay(cells, [], points, marks=[513])["attempts"]
        self.assertEqual((random["arguments"]["marker_index"], random["selected_marker_ordinal"]), (254, 256))
        self.assertEqual(random["source_marker"]["node_number"], 1)

    def test_time_or_weather_fields_preserve_unknown_path(self):
        cells = ["1", "", "100", "", "", "", "1", "test", "", "", "", "-1"]
        result = replay(cells, [], [])
        self.assertEqual(result["status"], "time_or_weather_branch")
        self.assertEqual(result["attempts"], [])

    def test_zero_distance_uses_rectangle_only_without_mesh_candidate(self):
        leaf_id = 0xA080000000000002
        leaf = RectNode(0, 0, 1, leaf_id, 1)
        tree = SimpleNamespace(root=RectNode(0, 0, 2, 0xA040000000000000, 3, [leaf]),
                               area_of=lambda x, z: leaf)
        navigation = SimpleNamespace(
            requests=("area/recttree.drt", "area/height.float"),
            components={"area/recttree.drt": tree, "area/height.float": SimpleNamespace(height=lambda x, z: 2.0)},
        )
        marker = {"position": [0.25, 1.5, 0.75], "yaw_raw": "-190.75"}
        result = resolve_refresh_marker(navigation, {"distance": 0}, marker)
        self.assertEqual((result["status"], result["navigation_id"], result["portal_yaw"]),
                         ("rectangle_bound", "0xa080000000000002", 350))
        self.assertEqual((result["portal_xz"], result["terrain_height_at_portal_xz"]), ([0.25, 0.75], 2.0))

        navigation.requests += ("area/02012.dnm",)
        mesh = {
            "vertices": [(0, 4, 0), (0, 8, 2), (2, 4, 0)], "faces": [(0, 1, 2)], "links": [0]
        }
        navigation.components["area/02012.dnm"] = mesh
        self.assertEqual(resolve_refresh_marker(navigation, {"distance": 0}, marker)["status"], "rectangle_bound")
        marker["position"][1] = 5.25
        bound = resolve_refresh_marker(navigation, {"distance": 0}, marker)
        self.assertEqual((bound["status"], bound["navigation_id"], bound["mesh_face"]["height"]),
                         ("mesh_bound", "0x6210000200000000", 5.5))
        navigation.requests += ("area/02013.dnm",)
        navigation.components["area/02013.dnm"] = mesh
        self.assertEqual(resolve_refresh_marker(navigation, {"distance": 0}, marker)["status"], "mesh_ambiguous")
        self.assertEqual(resolve_refresh_marker(navigation, {"distance": 1}, marker)["status"],
                         "positive_distance_branch")

    def test_positive_distance_still_same_cross_and_blocked_rectangles(self):
        # Root [0, 16) x [0, 16), split into 4 quadrants of width 8:
        # q=2: [0,8)x[0,8), q=3: [8,16)x[0,8), q=0: [0,8)x[8,16), q=1: [8,16)x[8,16)
        root_id = 0xA040000000000000
        west_id = 0xA080000000000002
        east_id = 0xA080000000000003
        south_id = 0xA080000000000000
        blocked_id = 0xE080000000000001  # bit 62 set -> blocked neighbor
        west = RectNode(0, 0, 8, west_id, 1)
        east = RectNode(8, 0, 8, east_id, 1)
        south = RectNode(0, 8, 8, south_id, 1)
        se = RectNode(8, 8, 8, blocked_id, 1)
        root = RectNode(0, 0, 16, root_id, 3, [south, se, west, east])
        tree = SimpleNamespace(
            root=root,
            nodes=[root, south, se, west, east],
            area_of=lambda x, z: next(
                (n for n in (west, east, south, se) if n.x <= x < n.x + n.width and n.z <= z < n.z + n.width),
                None,
            ),
        )
        navigation = SimpleNamespace(
            requests=("area/recttree.drt", "area/height.float"),
            components={
                "area/recttree.drt": tree,
                "area/height.float": SimpleNamespace(height=lambda x, z: 3.5),
            },
        )
        marker = {"position": [7.5, 1.0, 4.0], "yaw_raw": "0"}
        same = resolve_refresh_marker(navigation, {"distance": 1}, marker, direction_draw=0)
        self.assertEqual(same["status"], "rectangle_bound")
        self.assertEqual(same["navigation_id"], f"0x{west_id:016x}")
        self.assertEqual(same["portal_xz"], [7.5, 3.0])
        self.assertEqual(same["positive_distance"]["branch"], "same_rectangle")
        self.assertEqual(same["positive_distance"]["resolved_distance"], 1.0)

        crossed = resolve_refresh_marker(navigation, {"distance": 1}, marker, direction_draw=90)
        self.assertEqual(crossed["status"], "rectangle_bound")
        self.assertEqual(crossed["navigation_id"], f"0x{east_id:016x}")
        self.assertEqual(crossed["portal_xz"], [8.5, 4.0])
        self.assertEqual(crossed["positive_distance"]["branch"], "crossed_rectangle")
        self.assertEqual(crossed["positive_distance"]["start_navigation_id"], f"0x{west_id:016x}")

        blocked = resolve_refresh_marker(
            navigation, {"distance": 1}, marker, direction_draw=90, blocked_rect_ids=(east_id,),
        )
        self.assertEqual(blocked["status"], "rectangle_bound")
        self.assertEqual(blocked["navigation_id"], f"0x{west_id:016x}")
        self.assertEqual(blocked["positive_distance"]["branch"], "blocked_truncated")
        self.assertAlmostEqual(blocked["portal_xz"][0], 7.9, places=5)
        self.assertAlmostEqual(blocked["positive_distance"]["resolved_distance"], 0.4, places=5)

        row = {"raw_fields": ["3", "", "4003", "", "", "", "1", "test", "", "1"],
               "first_line": 4, "marker_alias": "test", "templates": {"candidates": [{"id": 4003, "status": "found"}]}}
        joined = {"refresh_kind": "still", "refresh_key": 3, "scene": {"id": 80}, "area": {"id": 980}, "records": [row]}
        area = SimpleNamespace(markers_xml_order=lambda alias, scene_id: [{"position": [7.5, 1.0, 4.0], "yaw_raw": "0"}])
        snapshot = SimpleNamespace(_area=lambda scene_id: area, query=lambda *args, **kwargs: joined,
                                   scenes={80: SimpleNamespace(navigation=navigation)})
        dispatched = WorldSnapshot.first_refresh_dispatch(
            snapshot, 80, 980, "still", 3, [0], [], direction_draws=[90],
        )
        self.assertEqual(dispatched["records"][0]["attempts"][0]["marker_navigation"]["navigation_id"],
                         f"0x{east_id:016x}")
        with self.assertRaisesRegex(ValueError, "missing a draw"):
            WorldSnapshot.first_refresh_dispatch(snapshot, 80, 980, "still", 3, [0], [], direction_draws=[])
        with self.assertRaisesRegex(ValueError, "unused draws"):
            WorldSnapshot.first_refresh_dispatch(snapshot, 80, 980, "still", 3, [0], [], direction_draws=[90, 0])

        npc_row = {"raw_fields": ["5", "", "6110", "", "", "", "1", "test", "", "1"],
                   "first_line": 6, "marker_alias": "test", "templates": {"candidates": [{"id": 6110, "status": "found"}]}}
        npc_joined = {"refresh_kind": "npc", "refresh_key": 5, "scene": {"id": 80}, "area": {"id": 980}, "records": [npc_row]}
        npc_snap = SimpleNamespace(_area=lambda scene_id: area, query=lambda *args, **kwargs: npc_joined,
                                   scenes={80: SimpleNamespace(navigation=navigation)})
        npc_dispatched = WorldSnapshot.first_refresh_dispatch(
            npc_snap, 80, 980, "npc", 5, [0], [], direction_draws=[90],
        )
        self.assertEqual(npc_dispatched["records"][0]["attempts"][0]["marker_navigation"]["navigation_id"],
                         f"0x{east_id:016x}")

    def test_npc_placement_keeps_cross_rectangle_line_unresolved(self):
        node = RectNode(0, 0, 1, 0xA080000000000002, 1)
        tree = SimpleNamespace(root=RectNode(0, 0, 2, 0xA040000000000000, 3, [node]))
        navigation = SimpleNamespace(components={"area/recttree.drt": tree, "area/sitelist.txt": {"trailer": 1}})
        attempt = {"template_status": "found",
                   "marker_navigation": {"status": "rectangle_bound", "navigation_id": "0xa080000000000002",
                                         "portal_xz": [0.25, 0.75]}}
        result = replay_npc_free_point(navigation, attempt, {"marked": [[0, 0]]})
        self.assertEqual(result["status"], "line_result_required")
        self.assertEqual(result["checked_cells"][-1]["target_xz"], [0.25, 1.25])
        self.assertEqual(result["added_marks"], [])
