from types import SimpleNamespace
import unittest

from scene_navigation_bindings import navigation_bindings, sitelist_mesh_key


class SceneNavigationBindingsTests(unittest.TestCase):
    def test_supported_site_ids_keep_the_decimal_suffix(self):
        self.assertEqual(sitelist_mesh_key("02020"), 0x02200000)
        self.assertEqual(sitelist_mesh_key("090511"), 0x0950000b)
        self.assertIsNone(sitelist_mesh_key("0905a"))
        self.assertIsNone(sitelist_mesh_key("0905"))

    def test_dar_endpoints_report_missing_meshes_invalid_faces_and_unresolved_rectangles(self):
        triangle = 0x6220000000000001
        invalid = 0x6220000000000009
        unknown = 0x6330000000000001
        rect_id = 0xe080000000000002
        absent_rect = 0xe080000000000003
        node = SimpleNamespace(area_id=rect_id, x=0, z=0, width=2048, state=2, children=[])
        root = SimpleNamespace(area_id=0xa040000000000000, x=0, z=0, width=4096, state=3, children=[node])
        nav = SimpleNamespace(entry=SimpleNamespace(scene_id=17), components={
            "area/recttree.drt": SimpleNamespace(root=root, nodes=[root, node], serialized_trailing_bytes=b"\0\0"),
            "area/relation.dar": SimpleNamespace(serialized_edges=[
                (triangle, rect_id), (rect_id, triangle), (invalid, rect_id), (unknown, absent_rect),
            ]),
            "area/sitelist.txt": {"sites": [{"id": "02020"}]},
            "area/02020.dnm": {"faces": [(0, 1, 2), (0, 2, 3)], "links": [1]},
        })
        result = navigation_bindings(nav)
        first, reverse, invalid_row, missing = result["relations"]
        self.assertEqual((first["from"], first["to"]), (reverse["to"], reverse["from"]))
        self.assertEqual((first["from"]["mesh_id"], first["from"]["face_in_link_list"]), ("02020", True))
        self.assertEqual(invalid_row["from"]["state"], "face_out_of_range")
        self.assertEqual((missing["from"]["state"], missing["to"]["state"]), ("mesh_key_missing", "rectangle_path_missing"))
        nav.components["area/sitelist.txt"]["sites"].append({"id": "020200"})
        ambiguous = navigation_bindings(nav)["relations"][0]["from"]
        self.assertEqual((ambiguous["state"], ambiguous["mesh_ids"]), ("mesh_key_ambiguous", ["02020", "020200"]))
