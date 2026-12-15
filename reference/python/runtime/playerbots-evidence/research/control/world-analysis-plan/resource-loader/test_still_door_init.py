from types import SimpleNamespace
import unittest

from still_door_init import initial_still_door_request
from table_loader import MissingRow, MissingTable


class StillDoorInitTest(unittest.TestCase):
    def test_initial_state_uses_referenced_row_and_first_leaf_key(self):
        rows = {
            87: {10: SimpleNamespace(cells=("", "", "", "", "7", "74*75"), path="still", line=2)},
            503: {74: SimpleNamespace(cells=("", "", "entry", "8"), path="leaf", line=3)},
            504: {8: SimpleNamespace(cells=("", "", "", "2"), path="state", line=4)},
        }
        tables = SimpleNamespace(table=lambda table_id: SimpleNamespace(row=rows[table_id].__getitem__))
        dispatch = {"scene_id": 1, "area_id": 2, "refresh_key": 3, "records": [
            {"status": "dispatch_inputs", "physical_line": 9, "attempts": [
                {"arguments": {"template_id": 10, "marker_alias": "marker"},
                 "source_marker": {"position": [1, 2, 3]}}
            ]}
        ]}
        request = initial_still_door_request(dispatch, tables)
        self.assertEqual(request["door_leaf"], {"table_id": 503, "key": 74, "path": "leaf", "line": 3})
        self.assertEqual(request["state_source"], {"table_id": 504, "key": 8, "path": "state", "line": 4})
        self.assertEqual(request["initial_state"], 2)
        self.assertFalse(request["closed"])

        for error in (MissingRow((504, 8)), MissingTable(504)):
            with self.subTest(error=type(error).__name__):
                def missing(key):
                    raise error

                tables.table = lambda table_id: SimpleNamespace(
                    row=missing if table_id == 504 else rows[table_id].__getitem__
                )
                fallback = initial_still_door_request(dispatch, tables)
                self.assertEqual(fallback["default_state_key"], 8)
                self.assertIsNone(fallback["state_source"])
                self.assertEqual(fallback["initial_state"], 0)
                self.assertTrue(fallback["closed"])

    def test_unresolved_refresh_branch_does_not_emit_a_request(self):
        dispatch = {"records": [{"status": "time_or_weather_branch", "attempts": []}]}
        with self.assertRaisesRegex(ValueError, "ordinary immediate"):
            initial_still_door_request(dispatch, None)
