from datetime import datetime
from pathlib import Path
import sys
import unittest

LOADER_DIR = Path(__file__).resolve().parent
sys.path[:0] = [
    str(LOADER_DIR),
    str(LOADER_DIR.parent / "batch2-table-loader"),
    str(LOADER_DIR.parent / "batch1-table-reader"),
]
from resource_mount import MountedResource
from table_loader import Registration, load_table
from world_event_runtime import INACTIVE, RUNNING, WAITING, WINDOW_CLOSED, WorldEventRuntime


COLUMN_TYPES = (0, 0, 0, 0, 0, 4, 4, 4, 4, 0, 0, 0, 0, 0, 0, 4, 0, 0)


def build_event_table(rows):
    header = "\t".join(f"c{i}" for i in range(18))
    lines = [header]
    for row in rows:
        cells = [""] * 18
        for index, value in row.items():
            cells[index] = str(value)
        lines.append("\t".join(cells))
    raw = ("\r\n".join(lines) + "\r\n").encode("utf-8")
    reg = Registration(3, 1, ("world_event", "3", "world_event", "1", "1", "1", "*".join(map(str, COLUMN_TYPES))))
    member = MountedResource("dynamicmb", "world_event.txt", raw, "disk", "world_event.txt", mtime_seconds=100)
    return load_table(reg, lambda _path: member)


def event_row(event_id, *, enabled=1, event_type=3, period=3, date_start="", date_end="",
              time_start="10*0", time_end="11*0", detail_id=80):
    return {
        1: event_id, 2: enabled, 3: event_type, 4: period,
        5: date_start, 6: date_end, 7: time_start, 8: time_end, 17: detail_id,
    }


class WorldEventRuntimeTests(unittest.TestCase):
    def test_same_id_reuses_object_cancels_old_timers_and_reschedules(self):
        runtime = WorldEventRuntime()
        t0 = datetime(2014, 1, 7, 9, 55, 0)
        init = runtime.initialize(build_event_table([event_row(7, detail_id=80)]), t0)
        obj_id = init["events"][0]["object_id"]
        old_handle = init["events"][0]["timers"][0]["handle_id"]
        self.assertEqual((init["events"][0]["state"], init["events"][0]["timers"][0]["delay_steps"]), (WAITING, 7500))

        reconciled = runtime.reconcile(build_event_table([event_row(7, detail_id=81)]), t0)
        self.assertEqual(len(reconciled["events"]), 1)
        updated = reconciled["events"][0]
        self.assertEqual((updated["object_id"], updated["detail_id"], updated["state"]), (obj_id, 81, WAITING))
        self.assertEqual(updated["timers"][0]["delay_steps"], 7500)
        self.assertNotEqual(updated["timers"][0]["handle_id"], old_handle)
        actions = [step["action"] for step in reconciled["trace"]]
        self.assertEqual(actions, ["reset_and_init", "cancel_timer", "refresh_detail", "schedule_timer"])

    def test_running_object_keeps_old_row_and_timers_on_disable_or_missing(self):
        t0 = datetime(2014, 1, 7, 9, 55, 0)
        for new_rows in ([], [event_row(7, enabled=0, detail_id=81)]):
            with self.subTest(rows=len(new_rows)):
                runtime = WorldEventRuntime()
                init = runtime.initialize(build_event_table([event_row(7, detail_id=80)]), t0)
                before = runtime.transition(7, RUNNING)["event"]
                reconciled = runtime.reconcile(build_event_table(new_rows), t0)
                self.assertEqual(reconciled["events"], [before])
                self.assertEqual(reconciled["trace"], [{"action": "skip_running", "object_id": 1, "event_id": 7}])

    def test_missing_key_cancels_pending_but_retains_object_in_list(self):
        runtime = WorldEventRuntime()
        t0 = datetime(2014, 1, 7, 9, 55, 0)
        init = runtime.initialize(build_event_table([event_row(7, detail_id=80)]), t0)
        obj_id = init["events"][0]["object_id"]
        reconciled = runtime.reconcile(build_event_table([]), t0)
        self.assertEqual(len(reconciled["events"]), 1)
        item = reconciled["events"][0]
        self.assertEqual((item["object_id"], item["state"], item["timers"], item["detail_id"]),
                         (obj_id, INACTIVE, [], 80))
        self.assertEqual([step["action"] for step in reconciled["trace"]],
                         ["invalidate_missing", "cancel_timer", "refresh_detail"])

    def test_different_id_invalidates_old_and_appends_immediate_begin(self):
        runtime = WorldEventRuntime()
        runtime.initialize(build_event_table([event_row(7, detail_id=80)]), datetime(2014, 1, 7, 9, 55, 0))
        reconciled = runtime.reconcile(
            build_event_table([event_row(8, detail_id=82, time_start="10*0", time_end="11*0")]),
            datetime(2014, 1, 7, 10, 0, 0),
        )
        self.assertEqual(len(reconciled["events"]), 2)
        old_item, new_item = reconciled["events"]
        self.assertEqual((old_item["event_id"], old_item["state"], old_item["timers"]), (7, INACTIVE, []))
        self.assertEqual((new_item["event_id"], new_item["state"], new_item["timers"], new_item["begin_requests"]),
                         (8, WAITING, [], 1))
        self.assertNotEqual(old_item["object_id"], new_item["object_id"])

    def test_after_window_outside_date_and_type_random_offsets(self):
        runtime = WorldEventRuntime()
        after = runtime.initialize(
            build_event_table([
                event_row(1, time_start="10*0", time_end="11*0"),
                event_row(2, period=2, date_start="1", date_end="1", time_start="10*0", time_end="12*0"),
            ]),
            datetime(2014, 1, 7, 11, 0, 0),
        )
        self.assertEqual([(e["event_id"], e["state"], e["timers"]) for e in after["events"]],
                         [(1, WINDOW_CLOSED, []), (2, INACTIVE, [])])

        offset_init = runtime.initialize(
            build_event_table([event_row(5, event_type=5), event_row(7, event_type=7)]),
            datetime(2014, 1, 7, 9, 55, 0),
            random_offset_mod10=2,
        )
        # Base 300s -> type 5 adds 120s (420*25=10500), type 7 adds 6s (306*25=7650)
        self.assertEqual([e["timers"][0]["delay_steps"] for e in offset_init["events"]], [10500, 7650])
