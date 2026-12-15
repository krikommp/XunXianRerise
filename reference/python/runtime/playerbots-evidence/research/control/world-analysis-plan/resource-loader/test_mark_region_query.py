import unittest
from xml.etree.ElementTree import fromstring

from mark_region_query import _intersections, query_mark_region
from scene_mark_regions import mark_regions


def square(area_id, secondary=0, region_type="SCN"):
    return fromstring(f"""<value><Type>{region_type}</Type><Param>{area_id}*{secondary}</Param><Points>
        <value><Pos>{{100,0,100}}</Pos></value><value><Pos>{{110,0,100}}</Pos></value>
        <value><Pos>{{110,0,110}}</Pos></value><value><Pos>{{100,0,110}}</Pos></value></Points></value>""")


def records(*nodes):
    root = fromstring("<Root><Mark><Regions /></Mark></Root>")
    root.find("./Mark/Regions").extend(nodes)
    return mark_regions(root, None)


class RegionQueryTest(unittest.TestCase):
    def test_single_record_and_mixed_type_cell_have_different_geometry_checks(self):
        one = records(square(1))
        check = query_mark_region(one, 98, 0, 98, 0)
        self.assertEqual(check["winner"]["decision"], "single_record_type_match")
        mixed = records(square(1), square(2, region_type="SCRIPT"))
        check = query_mark_region(mixed, 98, 0, 98, 0)
        self.assertEqual(check["state"], "no_match")
        self.assertEqual([item["decision"] for item in check["candidates"]], ["outside_polygon", "type_mismatch"])

    def test_height_threshold_and_duplicate_region_identity(self):
        data = records(square(1), square(1, 10))
        previous = query_mark_region(data, 105, 10.9, 105, 0)
        chosen = query_mark_region(data, 105, 11, 105, 0)
        self.assertEqual(previous["winner"]["index"], 0)
        self.assertEqual(chosen["winner"]["index"], 1)
        self.assertEqual(chosen["winner"]["decision"], "selected_by_height_parameter")
        self.assertEqual([item["area_id"] for item in chosen["candidates"]], [1, 1])

    def test_polygon_boundary_uses_segment_intersection_count(self):
        square_xz = [(100, 100), (110, 100), (110, 110), (100, 110)]
        self.assertEqual(_intersections(square_xz, 100, 105), 2)
        self.assertEqual(_intersections(square_xz, 110, 105), 1)
