from types import SimpleNamespace
import unittest
from xml.etree.ElementTree import fromstring

from scene_mark_regions import mark_regions


class SceneMarkRegionsTest(unittest.TestCase):
    def test_preserves_duplicate_id_and_distinguishes_tagged_points(self):
        mark = fromstring("""
            <Root><Mark><Regions>
                <value><Type>SCN</Type><Param>42</Param><Points>
                    <value><Pos>{0,0,0}</Pos><Type /></value>
                    <value><Alias>start</Alias><Type>NPC</Type><Pos>{1,2,3}</Pos></value>
                    <value><Pos>bad</Pos></value>
                </Points></value>
                <value><Type>SCN</Type><Param>42*-50</Param></value>
                <value><Type>OTHER</Type><Param>42</Param></value>
            </Regions></Mark></Root>
        """)
        business = SimpleNamespace(registered=((42, SimpleNamespace(path="scn/area_info.txt", line=7)),))
        regions = mark_regions(mark, business)
        self.assertEqual([row["area_id"] for row in regions], [42, 42, None])
        self.assertEqual([row["index"] for row in regions], [0, 1, 2])
        self.assertEqual(regions[0]["area_row"], {"path": "scn/area_info.txt", "line": 7})
        self.assertEqual([point["type"] for point in regions[0]["points"]], ["", "NPC", None])
        self.assertEqual([point["position"] for point in regions[0]["points"]], [[0, 0, 0], [1, 2, 3], None])
        self.assertEqual(regions[0]["shape"], "invalid_vertex_position")
        self.assertEqual(regions[0]["vertex_count"], 3)
        self.assertEqual(regions[0]["untagged_point_count"], 2)
        self.assertEqual(regions[1]["parameter_secondary"], -50)
