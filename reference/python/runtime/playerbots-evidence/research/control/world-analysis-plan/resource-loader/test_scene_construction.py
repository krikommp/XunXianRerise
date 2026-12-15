from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_world_snapshot import WorldSnapshot
from area_query import AreaQueryError
from scene_construction import construct_scene


class SceneConstructionTests(unittest.TestCase):
    def test_missing_definition_and_unusable_refresh_do_not_stop_next_area(self):
        world = SimpleNamespace(main=None, scripts={}, script_sources={})
        areas = SimpleNamespace(effective_ids=(4, 8, 11),
                                registered=((4, SimpleNamespace(line=9)), (11, SimpleNamespace(line=10))))
        scene = SimpleNamespace(business_areas=areas, navigation=None, prepare_queries=lambda world: None)
        script = {"arguments": [{"name": "scene_auto_id", "value": None}, {"name": "area_id", "value": 4}]}
        plan = {"state": "collected", "scenes": [{"area_requests": [{"area_id": 4, **script}]}]}
        with patch("scene_construction.preload_script_requests", return_value=plan), patch(
            "scene_construction.area_first_refresh",
            side_effect=[AreaQueryError("invalid_component", "placeholder"), {"routes": []}],
        ) as refresh:
            receipt, _ = construct_scene(world, scene, {"scene_id": 1}, 3, 0)
        self.assertEqual([call.args[3] for call in refresh.call_args_list], [4, 11])
        self.assertEqual(receipt["area_index_ids"], [4, 11])
        self.assertEqual(receipt["area_list_ids"], [4, 11])
        self.assertEqual([row["state"] for row in receipt["areas"]], ["registered", "area_definition_missing", "registered"])
        self.assertEqual(receipt["areas"][0]["first_refresh"]["state"], "invalid_component")
        self.assertEqual(receipt["areas"][0]["script_request"]["arguments"][0]["value"], 3)
        self.assertIsNone(script["arguments"][0]["value"])
