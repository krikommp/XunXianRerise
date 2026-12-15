"""Evaluate explicit offline snapshots of the loose world-event table."""

import os
from pathlib import Path
import stat

from resource_mount import MountedResource
from table_loader import AmbiguousRow, MissingRow, TableLoadError, TableManager, load_table, typed_value
from world_event_schedule import EVENT_TABLE, world_event_plan


MEMBER_PATH = "world_event.txt"


class WorldEventReload:
    def __init__(self, resources):
        member = resources.read("dynamicmb", MEMBER_PATH)
        manager = TableManager.load(
            lambda path: member if path == MEMBER_PATH else resources.read("dynamicmb", path), [EVENT_TABLE])
        self.active = manager.table(EVENT_TABLE)
        if self.active.registration.paths != (MEMBER_PATH,) or member.mtime_seconds is None:
            raise ValueError("dynamic table 3 does not identify one timestamped world_event.txt member")
        self.mtime = member.mtime_seconds
        self.observed_mtime = self.mtime
        self.previous = None

    def describe(self, event_ids):
        values = []
        for key in event_ids:
            try:
                row = self.active.row(key)
                values.append({"event_id": key, "line": row.line, "enabled_raw": row.cells[2] if len(row.cells) > 2 else None})
            except AmbiguousRow:
                values.append({"event_id": key, "state": "ambiguous"})
            except MissingRow:
                values.append({"event_id": key, "state": "missing"})
        return {"mtime_seconds": self.mtime, "member": self.active.members[0],
                "records": len(self.active.records), "indexed_keys": len(self.active.by_key), "events": values}

    def cell(self, event_id, column):
        if column < 0:
            raise ValueError("column must be nonnegative")
        raw, code = self.active.cell(event_id, column)
        return {"event_id": event_id, "column": column, "raw": raw, "value": typed_value(raw, code),
                "line": self.active.row(event_id).line, "mtime_seconds": self.mtime}

    def plan(self, event_ids, at):
        prior, mtime = self.previous if self.previous is not None else (None, None)
        return {**world_event_plan(self.active, prior, event_ids, at=at),
                "active_mtime_seconds": self.mtime, "previous_mtime_seconds": mtime}

    def check(self, path, event_ids):
        path = Path(path)
        sample = None
        reload_requested = False

        def report(state, **details):
            return {"state": state, "candidate_mtime_seconds": sample, "observed_mtime_seconds": self.observed_mtime,
                    "reload_requested": reload_requested, "active": self.describe(event_ids), **details}

        try:
            observed = path.stat()
            if not stat.S_ISREG(observed.st_mode):
                raise ValueError("world event candidate must be a regular file")
            sample = observed.st_mtime_ns // 1_000_000_000
            if not 0 < sample < 2**31:
                return report("invalid_mtime")
            if sample == self.observed_mtime:
                return report("unchanged")
            self.observed_mtime = sample
            reload_requested = True
            with path.open("rb") as stream:
                before = os.fstat(stream.fileno())
                if (observed.st_dev, observed.st_ino, observed.st_size, observed.st_mtime_ns) != (
                    before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns
                ):
                    raise ValueError("candidate changed between stat and opening")
                data = stream.read()
                after = os.fstat(stream.fileno())
            if before.st_mtime_ns != after.st_mtime_ns or before.st_size != len(data) or after.st_size != len(data):
                raise ValueError("candidate changed during reading")
            member = MountedResource("dynamicmb", MEMBER_PATH, data, "disk", str(path), mtime_seconds=sample)
            table = load_table(self.active.registration, lambda _path: member)
        except FileNotFoundError:
            return report("rejected", reason="missing_after_stat") if reload_requested else report("missing")
        except (OSError, ValueError) as exc:
            return report("rejected", reason=exc.code if isinstance(exc, TableLoadError) else type(exc).__name__,
                          detail=str(exc))
        self.previous = (self.active, self.mtime)
        self.active, self.mtime = table, sample
        return report("replaced")


class ResidentEventWatch:
    """Run the startup check and reschedule from each consumed logic-step deadline."""

    def __init__(self, event_table, path, *, interval_steps):
        self.event_table = event_table
        self.path = path
        self.interval_steps = interval_steps
        self.checks = 0
        self._check(0)

    def _check(self, world_step):
        self.last_check = {**self.event_table.check(self.path, ()), "world_step": world_step}
        self.checks += 1
        self.next_check_step = world_step + self.interval_steps
        return self.last_check

    def advance(self, clock_result):
        if not clock_result["world_steps"] or clock_result["total_world_steps"] < self.next_check_step:
            return None
        return self._check(self.next_check_step)

    def summary(self):
        return {"scope": "offline_resident_event_watch", "interval_steps": self.interval_steps,
                "checks": self.checks, "next_check_step": self.next_check_step, "last_check": self.last_check}
