"""Reconcile resident world-event objects across dynamic table 3 reloads."""

from dataclasses import dataclass, field
from datetime import datetime

from read_table import parse_int
from world_event_schedule import _event, configured_flag


INACTIVE, WAITING, RUNNING, WINDOW_CLOSED = 0, 1, 2, 3
LOGIC_FPS = 25


@dataclass
class WorldEventObject:
    object_id: int
    event_id: int
    state: int = INACTIVE
    event_type: int = 0
    detail_id: int = 0
    row_line: int | None = None
    enabled_raw: str | None = None
    timers: list[dict] = field(default_factory=list)
    begin_requests: int = 0

    def snapshot(self):
        return {
            "object_id": self.object_id,
            "event_id": self.event_id,
            "state": self.state,
            "event_type": self.event_type,
            "detail_id": self.detail_id,
            "row_line": self.row_line,
            "enabled_raw": self.enabled_raw,
            "timers": [dict(timer) for timer in self.timers],
            "begin_requests": self.begin_requests,
        }


class WorldEventRuntime:
    """Two-pass CWorldEventMng reconciliation over loaded dynamic table 3."""

    def __init__(self, *, logic_fps=LOGIC_FPS):
        self.logic_fps = logic_fps
        self.events: list[WorldEventObject] = []
        self._next_object_id = 1
        self._next_timer_id = 1

    def _new_object(self, event_id):
        obj = WorldEventObject(object_id=self._next_object_id, event_id=event_id)
        self._next_object_id += 1
        return obj

    def _clear_timers(self, event, trace):
        for timer in event.timers:
            trace.append({
                "action": "cancel_timer",
                "object_id": event.object_id,
                "event_id": event.event_id,
                "handle_id": timer["handle_id"],
            })
        event.timers.clear()

    def _set_state(self, event, new_state, detail_id, trace):
        event.state = new_state
        trace.append({
            "action": "refresh_detail",
            "object_id": event.object_id,
            "event_id": event.event_id,
            "detail_id": detail_id,
            "state": new_state,
        })

    def _eval_row(self, table, row, at, *, random_offset_mod10=0):
        event_id = parse_int(row.cells[1]) if len(row.cells) > 1 and row.cells[1] else 0
        event_type = parse_int(row.cells[3]) if len(row.cells) > 3 and row.cells[3] else 0
        detail_id = parse_int(row.cells[17]) if len(row.cells) > 17 and row.cells[17] else 0
        enabled_raw = row.cells[2] if len(row.cells) > 2 else None
        flag = configured_flag(table, event_id)
        timing = _event(table, event_id, at)
        evaluation = timing.get("evaluation")
        if flag["enabled"] is not True or evaluation is None or not evaluation["date_matches"]:
            return event_type, detail_id, enabled_raw, INACTIVE, None
        start = datetime.fromisoformat(evaluation["start"])
        end = datetime.fromisoformat(evaluation["end"])
        if start >= end or at >= end:
            return event_type, detail_id, enabled_raw, WINDOW_CLOSED, None
        delay_seconds = 0 if at >= start else int((start - at).total_seconds())
        offset = random_offset_mod10 % 10
        if event_type == 5:
            delay_seconds += 60 * offset
        elif event_type == 7:
            delay_seconds += 3 * offset
        return event_type, detail_id, enabled_raw, WAITING, delay_seconds

    def _on_init(self, event, table, row, at, trace, *, random_offset_mod10=0):
        event_type, detail_id, enabled_raw, new_state, delay_seconds = self._eval_row(
            table, row, at, random_offset_mod10=random_offset_mod10,
        )
        event.row_line = row.line
        event.enabled_raw = enabled_raw
        event.event_type = event_type
        event.detail_id = detail_id
        trace.append({
            "action": "reset_and_init",
            "object_id": event.object_id,
            "event_id": event.event_id,
            "row_line": row.line,
            "detail_id": detail_id,
        })
        self._clear_timers(event, trace)
        self._set_state(event, new_state, detail_id, trace)
        if new_state != WAITING:
            return
        if delay_seconds == 0:
            event.begin_requests += 1
            trace.append({
                "action": "begin_immediate",
                "object_id": event.object_id,
                "event_id": event.event_id,
            })
            return
        timer = {
            "handle_id": self._next_timer_id,
            "kind": 0,
            "delay_steps": delay_seconds * self.logic_fps,
        }
        self._next_timer_id += 1
        event.timers.append(timer)
        trace.append({
            "action": "schedule_timer",
            "object_id": event.object_id,
            "event_id": event.event_id,
            **timer,
        })

    def _chg_event_invalid(self, event, trace):
        if event.state in (INACTIVE, RUNNING):
            return
        trace.append({
            "action": "invalidate_missing",
            "object_id": event.object_id,
            "event_id": event.event_id,
        })
        self._clear_timers(event, trace)
        self._set_state(event, INACTIVE, event.detail_id, trace)

    def _validate_at(self, at):
        if at.tzinfo is not None:
            raise ValueError("world-event runtime requires a naive local datetime")

    def _selected(self, event_ids):
        if event_ids is None:
            return None
        if not isinstance(event_ids, (list, tuple, set)) or any(type(item) is not int for item in event_ids):
            raise ValueError("event_ids must be an array of integers")
        return set(event_ids)

    def initialize(self, table, at, *, event_ids=None, random_offset_mod10=0):
        self._validate_at(at)
        selected = self._selected(event_ids)
        self.events = []
        trace = []
        for row in table.records:
            event_id = parse_int(row.cells[1]) if len(row.cells) > 1 and row.cells[1] else 0
            if selected is not None and event_id not in selected:
                continue
            event = self._new_object(event_id)
            self._on_init(event, table, row, at, trace, random_offset_mod10=random_offset_mod10)
            self.events.append(event)
            trace.append({
                "action": "append_object",
                "object_id": event.object_id,
                "event_id": event.event_id,
            })
        return {
            "scope": "offline_world_event_runtime",
            "operation": "initialize",
            "at": at.isoformat(),
            "events": [event.snapshot() for event in self.events],
            "trace": trace,
        }

    def reconcile(self, table, at, *, event_ids=None, random_offset_mod10=0):
        self._validate_at(at)
        selected = self._selected(event_ids)
        trace = []
        for event in self.events:
            if event.state == RUNNING:
                trace.append({
                    "action": "skip_running",
                    "object_id": event.object_id,
                    "event_id": event.event_id,
                })
                continue
            if event.event_id not in table.ambiguous and (row := table.by_key.get(event.event_id)) is not None:
                self._on_init(event, table, row, at, trace, random_offset_mod10=random_offset_mod10)
            else:
                self._chg_event_invalid(event, trace)

        for row in table.records:
            event_id = parse_int(row.cells[1]) if len(row.cells) > 1 and row.cells[1] else 0
            if selected is not None and event_id not in selected:
                continue
            if event_id != 0 and any(existing.event_id == event_id for existing in self.events):
                continue
            event = self._new_object(event_id)
            self._on_init(event, table, row, at, trace, random_offset_mod10=random_offset_mod10)
            self.events.append(event)
            trace.append({
                "action": "append_object",
                "object_id": event.object_id,
                "event_id": event.event_id,
            })

        return {
            "scope": "offline_world_event_runtime",
            "operation": "reconcile",
            "at": at.isoformat(),
            "events": [event.snapshot() for event in self.events],
            "trace": trace,
        }

    def transition(self, event_id, new_state):
        if new_state not in (RUNNING, WINDOW_CLOSED):
            raise ValueError("transition target state must be 2 (running) or 3 (window_closed)")
        matches = [event for event in self.events if event.event_id == event_id]
        if len(matches) != 1:
            raise LookupError(f"expected one runtime object for event_id {event_id}, found {len(matches)}")
        event = matches[0]
        event.state = new_state
        return {"scope": "offline_world_event_runtime", "operation": "transition", "event": event.snapshot()}

    def state(self, event_ids=None):
        selected = self._selected(event_ids)
        items = [event.snapshot() for event in self.events if selected is None or event.event_id in selected]
        return {"scope": "offline_world_event_runtime", "operation": "state", "events": items}
