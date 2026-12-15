"""Fixture checks for combining offline world-event inputs."""

from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from resource_mount import WorldResources
from test_scene_catalog import FixtureResources
from world_data import TableSet, WorldData
from world_event_notices import world_event_notice_index
from world_event_scripts import world_event_end_index, world_event_phase_index
from world_event_state import world_event_state_report


class WorldEventStateTests(unittest.TestCase):
    def test_notice_candidates_preserve_order_and_resolve_in_client_table_only(self):
        resources = FixtureResources("")
        event_types = "*".join(["0"] * 10 + ["4"] * 4 + ["0"] * 2)
        row = ["event", "5", "1", "3", *([""] * 6), "65545*2*9", "", "0", "2*65535*65535", "", ""]
        resources.files.update({
            ("mb", "index_list.txt"): b"header\nText\t28\ttext\t0\t0\t0\t0*1\n",
            ("mb", "text.txt"): b"9\ttext from client\n",
            ("dynamicmb", "index_list.txt"): f"header\nEvents\t3\tevents\t1\t1\t0\t{event_types}\n".encode(),
            ("dynamicmb", "events.txt"): ("header\n" + "\t".join(row) + "\n").encode(),
        })
        events = TableSet.load(resources, "dynamicmb", (3,)).manager.table(3)
        client_tables = TableSet.load(resources, "mb", (28,))
        result = world_event_notice_index(events, client_tables=client_tables)
        notice = result["events"][0]["notices"]
        self.assertEqual([(item["ordinal"], item["id"]) for item in notice["begin"]["candidates"]],
                         [(0, 65545), (1, 2), (2, 9)])
        self.assertEqual(notice["begin"]["candidates"][0]["client_text_key"], 9)
        self.assertEqual(notice["step"]["candidates"][0]["request_state"], "nonpositive_id")
        targets = result["events"][0]["scope_field"]["targets"]
        self.assertEqual([item["signed_route"] for item in targets], [-1, -1])
        self.assertEqual(notice["end"]["state"], "empty")
        self.assertEqual(result["client_text"]["entries"][2]["state"], "missing")
        self.assertEqual(result["client_text"]["entries"][9]["text_raw"], "text from client")
        self.assertNotIn("client_text", world_event_notice_index(events))

        area_types = "*".join(["0"] * 16 + ["4"])
        resources.files["mb", "index_list.txt"] += f"Areas\t121\tareas\t1\t1\t0\t{area_types}\n".encode()
        area = ["area", "19", *([""] * 14), "71*80"]
        resources.files["mb", "areas.txt"] = ("header\n" + "\t".join(area) + "\n").encode()
        row[13] = "3*19*99*19"
        resources.files["dynamicmb", "events.txt"] = ("header\n" + "\t".join(row) + "\n").encode()
        events = TableSet.load(resources, "dynamicmb", (3,)).manager.table(3)
        areas = TableSet.load(resources, "mb", (121,)).manager.table(121)
        scope = world_event_notice_index(events, areas=areas)["events"][0]["scope_field"]
        self.assertEqual([item.get("scene_id") for item in scope["targets"]], [71, None, 71])
        self.assertEqual(scope["targets"][1]["state"], "area_missing")

    def test_end_index_distinguishes_empty_zero_and_both_duplicate_lookups(self):
        resources = FixtureResources("")
        event_types = "*".join(["0"] * 15 + ["4"])
        events = [["event", str(key), "1", "3", *([""] * 11), parameters]
                  for key, parameters in ((5, ""), (6, "*8"), (7, "8extra*4"), (7, "300"))]
        callbacks = [["**id", "permission", "脚本名", *(["void WorldEvent_End(int)"] * 37)],
                     ["1", "0", "iPlayerID位置", *(["0"] * 37)]]
        callbacks += [[str(key), "0", module, *(["0"] * 36), flag]
                      for key, module, flag in ((8, "other", "1"), (9, "First", "0"), (8, "FIRST", "1"))]
        resources.files.update({
            ("mb", "index_list.txt"): b"header\nCallbacks\t149\tcallbacks\t0\t0\t0\t0*0*1\n",
            ("mb", "callbacks.txt"): ("\n".join("\t".join(row) for row in callbacks) + "\n").encode("gb18030"),
            ("dynamicmb", "index_list.txt"): f"header\nEvents\t3\tevents\t1\t1\t0\t{event_types}\n".encode(),
            ("dynamicmb", "events.txt"): ("header\n" + "\n".join("\t".join(row) for row in events) + "\n").encode(),
        })
        world = WorldData.load(resources, (149,), (3,))
        index = world_event_end_index(world)
        self.assertEqual([row["event_id"] for row in index["events"]], [5, 6, 7, 7])
        self.assertEqual([row["registration_id"] for row in index["events"]], [None, 0, 8, 300])
        self.assertEqual(index["registrations"][0]["module"], "脚本名")
        self.assertIsNone(index["registrations"][0]["connection"]["selected"])
        self.assertEqual(index["registrations"][8]["selected_numeric_row"], 5)
        selected = index["registrations"][8]["connection"]["selected"]
        self.assertEqual((selected["line"], selected["state"]), (4, "disabled"))
        self.assertEqual(index["registrations"][300]["state"], "registration_missing")
        events[2][9] = "30"
        resources.files["dynamicmb", "events.txt"] = (
            "header\n" + "\n".join("\t".join(row) for row in events) + "\n").encode()
        phases = world_event_phase_index(WorldData.load(resources, (149,), (3,)))
        interval = phases["events"][2]["step_interval"]
        self.assertEqual((interval["raw"], interval["minutes"], interval["interval_seconds"]), ("30", 30, 1800))
        self.assertEqual(phases["events"][0]["step_interval"]["kind"], "empty")
        self.assertEqual(phases["registrations"][8]["connections"]["end"], index["registrations"][8]["connection"])

    def test_configuration_calendar_and_routes_remain_independent(self):
        resources = FixtureResources("")
        rows = [
            ("1", "1", "3", "", "", "10*0", "12*0", "20"),
            ("2", "2", "3", "", "", "10*0", "12*0", "21"),
            ("3", "1", "3", "", "", "20*0", "22*0", "20"),
            ("4", "0", "4", "2014*0*1", "2014*1*7", "10*0", "12*0", "20"),
            ("5", "1", "4", "2014*0*1", "2014*1*7", "10*0", "12*0", "21"),
        ]
        events = [
            "\t".join(("event", key, enabled, "3", period, date_start, date_end, start, end, "",
                       *([""] * 6), "42", description))
            for key, enabled, period, date_start, date_end, start, end, description in rows
        ]
        resources.files.update({
            ("mb", "index_list.txt"): b"header\nActivities\t415\tactivities\t1\t1\t0\t1*0*1*1*1*1*1*0\n",
            ("mb", "activities.txt"): b"header\n\t20\t\t\t\t\t\t0\n\t21\t\t\t\t\t\t1\n",
            ("dynamicmb", "index_list.txt"): b"header\nEvents\t3\tevents\t1\t1\t0\t1*0*0*0*0*4*4*4*4*0\n",
            ("dynamicmb", "events.txt"): ("header\n" + "\n".join(events) + "\n").encode("ascii"),
        })
        world = WorldData.load(resources, (415,), (3,))
        resources.reads.clear()
        report = world_event_state_report(world, range(1, 7), at=datetime(2014, 1, 7, 11))
        self.assertFalse(report["runtime_state_observed"])
        matches = [event.get("checks", {}).get("enabled_and_schedule_match") for event in report["events"]]
        self.assertEqual(matches, [True, False, False, False, None, None])
        self.assertEqual(report["events"][1]["configuration_switch"]["value"], 2)
        self.assertEqual(report["events"][1]["join_inputs"]["participation"]["status"], "script")
        self.assertEqual(report["events"][2]["checks"]["enabled_and_date_match"], True)
        self.assertEqual(report["events"][5]["calendar"]["status"], "event_missing")
        self.assertEqual(report["summary"], {"events": 6, "enabled": 3, "inside_schedule": 2,
                                            "enabled_and_date_match": 2, "enabled_and_schedule_match": 1})
        self.assertEqual(resources.reads, [])

    def test_closed_snapshot_retains_its_inputs_after_a_loose_file_change(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dynamic = root / "dynamicmb"
            dynamic.mkdir()
            (dynamic / "index_list.txt").write_bytes(
                b"header\nEvents\t3\tevents\t1\t1\t0\t1*0*0*0*0*4*4*4*4*0\n")
            source = dynamic / "events.txt"
            disabled = b"header\nevent\t1\t0\t3\t3\t\t\t10*0\t12*0\t\n"
            source.write_bytes(disabled)
            namespaces = ("mb", "dynamicmb", "script")
            with WorldResources(root, namespaces) as mount:
                original = WorldData.load(mount, (), (3,))
            at = datetime(2014, 1, 7, 11)
            before = world_event_state_report(original, at=at)

            source.write_bytes(disabled.replace(b"event\t1\t0\t", b"event\t1\t1\t"))
            with WorldResources(root, namespaces) as mount:
                refreshed = WorldData.load(mount, (), (3,))
            after = world_event_state_report(refreshed, at=at)
            self.assertEqual(world_event_state_report(original, at=at), before)
            self.assertFalse(before["events"][0]["checks"]["enabled_and_schedule_match"])
            self.assertTrue(after["events"][0]["checks"]["enabled_and_schedule_match"])
            self.assertNotEqual(before["tables"]["events"]["members"][0]["sha256"],
                                after["tables"]["events"]["members"][0]["sha256"])
