from types import SimpleNamespace
import unittest

from scene_rectangle_paths import RectanglePaths


class RectanglePathsTests(unittest.TestCase):
    def test_encoded_lookup_is_separate_from_the_geometric_quadrant(self):
        leaf = SimpleNamespace(area_id=0xe080000000000002, x=2048, z=0, width=2048, state=2, children=[])
        root = SimpleNamespace(area_id=0xa040000000000000, x=0, z=0, width=4096, state=3, children=[leaf])
        index = RectanglePaths(SimpleNamespace(root=root, nodes=[root, leaf]))
        self.assertEqual(index.lookup(leaf.area_id), ("resolved", (1, leaf)))
        self.assertEqual(index.lookup(0xa080000000000002), ("rectangle_id_mismatch", None))
        self.assertEqual(index.lookup(0xe0c0000000000008), ("rectangle_parent_is_leaf", None))
        audit = index.audit()
        self.assertEqual(audit["geometry_path_matches"], 1)
        self.assertEqual((audit["issues"][0]["id_path"], audit["issues"][0]["geometry_path"]), ((2,), (3,)))
