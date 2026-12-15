"""Offline fixtures for the event calendar input reader."""

from datetime import datetime, timezone
import unittest

from test_scene_catalog import FixtureResources
from world_data import TableSet
from world_event_schedule import world_event_plan, world_event_schedule_report


def event_table(rows):
    resources = FixtureResources("")
    resources.files.update({
        ("dynamicmb", "index_list.txt"): b"header\nEvents\t3\tevents\t1\t1\t0\t1*0*0*0*0*4*4*4*4*0\n",
        ("dynamicmb", "events.txt"): ("header\n" + "\n".join(
            "\t".join(("event", str(key), "1", "3", *raw)) for key, raw in enumerate(rows, 1)
        )).encode("ascii"),
    })
    return TableSet.load(resources, "dynamicmb", (3,))


class WorldEventScheduleTests(unittest.TestCase):
    def test_plan_preserves_missing_and_added_events_across_versions(self):
        daily = ("3", "", "", "11*0", "23*0", "")
        single = event_table([daily]).manager.table(3)
        pair = event_table([daily, daily]).manager.table(3)
        at = datetime(2014, 1, 7, 10, 59, 59)
        added = world_event_plan(pair, single, (), at=at)["events"]
        removed = world_event_plan(single, pair, (), at=at)["events"]
        self.assertEqual([(row["event_id"], row["change"]) for row in added], [(1, "unchanged"), (2, "added")])
        self.assertEqual([(row["event_id"], row["change"]) for row in removed], [(1, "unchanged"), (2, "removed")])
        self.assertEqual(added[1]["previous"]["state"], "event_missing")
        self.assertEqual((removed[1]["current"]["state"], added[1]["current"]["seconds_until_start"]),
                         ("event_missing", 1))

    def test_all_periods_include_the_end_date_and_exclude_the_end_time(self):
        table = event_table([
            ("0", "1*1", "1*5", "11*0", "23*0", "30"),
            ("1", "1", "5", "11*0", "23*0", "3"),
            ("2", "5", "7", "11*0", "23*0", "0"),
            ("3", "", "", "11*0", "23*0", ""),
            ("4", "2014*1*1", "2014*1*5", "11*0", "23*0", "60"),
        ])
        start = world_event_schedule_report(table, at=datetime(2014, 1, 5, 11))["events"]
        end = world_event_schedule_report(table, at=datetime(2014, 1, 5, 23))["events"]
        self.assertEqual([event["period_kind"] for event in start], ["annual", "monthly", "weekly", "daily", "dated"])
        self.assertTrue(all(event["evaluation"]["inside_schedule"] for event in start))
        self.assertTrue(all(event["evaluation"]["date_matches"] for event in end))
        self.assertFalse(any(event["evaluation"]["inside_schedule"] for event in end))
        self.assertEqual([event["step_interval_seconds"] for event in start], [1800, 180, None, None, 3600])

    def test_midnight_carry_and_reversed_or_empty_windows(self):
        table = event_table([
            ("3", "", "", "23*0", "24*0", ""),
            ("3", "", "", "23*0", "1*0", ""),
            ("4", "2014*12*25", "2014*1*3", "0*0", "24*0", ""),
            ("2", "7", "1", "0*0", "24*0", ""),
            ("2", "", "7", "0*0", "24*0", ""),
            ("3", "", "", "", "", ""),
        ])
        rows = world_event_schedule_report(table, at=datetime(2014, 1, 5, 23, 59))["events"]
        self.assertEqual(rows[0]["fields"]["time_end"]["raw"], "24*0")
        self.assertEqual(rows[0]["evaluation"]["end"], "2014-01-06T00:00:00")
        self.assertEqual([row["evaluation"]["inside_schedule"] for row in rows],
                         [True, False, False, False, False, False])
        self.assertEqual(rows[5]["fields"]["time_start"], {"raw": "", "value": []})
        self.assertEqual(rows[5]["evaluation"]["start"], rows[5]["evaluation"]["end"])

    def test_invalid_constructor_input_and_missing_event_are_distinct(self):
        table = event_table([
            ("4", "2014*0*1", "2014*1*5", "0*0", "24*0", ""),
            ("4", "2014*1*0", "2014*1*5", "0*0", "24*0", ""),
            ("4", "2014*2*31", "2014*3*5", "0*0", "24*0", ""),
            ("3", "", "", "bad", "24*0", "5"),
        ])
        result = world_event_schedule_report(table, range(1, 6), at=datetime(2014, 3, 3))
        self.assertEqual([event["status"] for event in result["events"]],
                         ["unsupported_calendar_value", "unsupported_calendar_value", "loaded",
                          "invalid_schedule_field", "event_missing"])
        self.assertEqual(result["events"][2]["evaluation"]["calendar"]["start"], "2014-03-03")
        self.assertEqual(result["events"][3]["fields"]["interval_minutes"]["value"], 5)
        with self.assertRaisesRegex(ValueError, "without a time zone"):
            world_event_schedule_report(table, at=datetime(2014, 3, 3, tzinfo=timezone.utc))
