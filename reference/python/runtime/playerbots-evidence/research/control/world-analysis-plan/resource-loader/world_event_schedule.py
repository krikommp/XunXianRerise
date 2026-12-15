"""Decode and compare world-event calendar inputs offline."""

from collections import Counter
from datetime import date, datetime, time, timedelta

from read_table import parse_int
from table_loader import AmbiguousRow, MissingRow


EVENT_TABLE = 3
COLUMNS = ("period", "date_start", "date_end", "time_start", "time_end", "interval_minutes")
PERIODS = {0: "annual", 1: "monthly", 2: "weekly", 3: "daily", 4: "dated"}


def _value(raw, vector):
    if raw == "":
        return [] if vector else 0
    if vector:
        return [parse_int(part) if part else 0 for part in raw.split("*")]
    return parse_int(raw)


def _components(values, count):
    return (values + [0] * count)[:count]


def _calendar_date(year, month, day):
    if not 1 <= day <= 31:
        raise ValueError("day is outside the date constructor's input range")
    return date(year, month, 1) + timedelta(days=day - 1)


def _local_time(day, values):
    hour, minute = _components(values, 2)
    return datetime.combine(day, time.min) + timedelta(hours=hour, minutes=minute)


def _calendar_match(period, start, end, today):
    if period == 3:
        return True, {"kind": "daily"}
    if period == 2:
        low, high = _components(start, 1)[0], _components(end, 1)[0]
        weekday = today.isoweekday()
        return bool(low and high and low <= weekday <= high), {
            "kind": "weekday_range", "start": low, "end": high, "weekday": weekday,
        }
    prefix = {0: (today.year,), 1: (today.year, today.month), 4: ()}[period]
    count = 3 - len(prefix)
    first = _calendar_date(*prefix, *_components(start, count))
    last = _calendar_date(*prefix, *_components(end, count))
    return first <= today <= last, {"kind": "date_range", "start": first.isoformat(), "end": last.isoformat()}


def _evaluate(period, fields, at):
    today = at.date()
    date_matches, calendar = _calendar_match(period, fields["date_start"]["value"], fields["date_end"]["value"], today)
    start = _local_time(today, fields["time_start"]["value"])
    end = _local_time(today, fields["time_end"]["value"])
    time_matches = start <= at < end
    return {"calendar": calendar, "date_matches": date_matches, "start": start.isoformat(),
            "end": end.isoformat(), "time_matches": time_matches, "inside_schedule": date_matches and time_matches}


def _event(table, event_id, at):
    try:
        row = table.row(event_id)
    except AmbiguousRow:
        return {"event_id": event_id, "status": "event_ambiguous"}
    except MissingRow:
        return {"event_id": event_id, "status": "event_missing"}
    result = {"event_id": event_id, "source": {"path": row.path, "line": row.line}, "fields": {}}
    errors = []
    for column, name in enumerate(COLUMNS, 4):
        raw = row.cells[column] if len(row.cells) > column else None
        field = {"raw": raw, "value": None}
        result["fields"][name] = field
        if raw is None:
            errors.append((column, "missing_schedule_column"))
            continue
        try:
            field["value"] = _value(raw, 5 <= column <= 8)
        except ValueError:
            errors.append((column, "invalid_schedule_field"))
    if errors:
        column, status = errors[0]
        return {**result, "status": status, "column": column}
    fields = result["fields"]
    period = fields["period"]["value"]
    if period not in PERIODS:
        return {**result, "status": "unsupported_period"}
    result["period_kind"] = PERIODS[period]
    interval = fields["interval_minutes"]["value"]
    result["step_interval_seconds"] = interval * 60 if interval > 0 else None
    if at is not None:
        try:
            result["evaluation"] = _evaluate(period, fields, at)
        except (ValueError, OverflowError):
            return {**result, "status": "unsupported_calendar_value"}
    return {**result, "status": "loaded"}


def configured_flag(table, event_id):
    row = table.row(event_id)
    raw = row.cells[2] if len(row.cells) > 2 else None
    try:
        value = parse_int(raw) if raw else (0 if raw == "" else None)
    except ValueError:
        value = None
    return {"column": 2, "raw": raw, "value": value, "enabled": value == 1 if value is not None else None}


def condition_match(enabled, comparison):
    if enabled is False or comparison is False:
        return False
    if enabled is True and comparison is True:
        return True
    return None


def scheduled_inputs(table, event_ids=(), *, at=None):
    if at is not None and at.tzinfo is not None:
        raise ValueError("schedule comparison requires a local date and time without a time zone")
    if table is None or not table.members:
        return "event_table_unavailable", []
    if table.registration.key_column != 1:
        return "unexpected_key_column", []
    if table.column_types[4:10] != (0, 4, 4, 4, 4, 0):
        return "unexpected_schedule_column_types", []
    return "loaded", [_event(table, event_id, at) for event_id in tuple(event_ids) or tuple(table.by_key)]


def world_event_schedule_report(dynamic, event_ids=(), *, at=None):
    """Read the loaded table. An optional comparison time uses the local civil calendar."""
    result = {"scope": "offline_world_event_schedule_inputs", "table": dynamic.table_info(EVENT_TABLE),
              "columns": {name: i for i, name in enumerate(COLUMNS, 4)},
              "at": at.isoformat() if at is not None else None, "events": [], "statuses": {}}
    status, rows = scheduled_inputs(dynamic.manager.tables.get(EVENT_TABLE), event_ids, at=at)
    return {**result, "status": status, "events": rows, "statuses": dict(Counter(row["status"] for row in rows))}


def world_event_plan(table, prior, event_ids, *, at):
    """Project current and preceding table inputs at the same explicit civil time."""
    ids = tuple(dict.fromkeys(event_ids or (*table.by_key, *(prior.by_key if prior is not None else ()))))

    def project(version):
        status, rows = scheduled_inputs(version, ids, at=at)
        states = {}
        for timing in rows:
            event_id = timing["event_id"]
            flag = configured_flag(version, event_id) if "source" in timing else None
            calendar = timing.get("evaluation")
            inside = calendar.get("inside_schedule") if calendar is not None else None
            matched = condition_match(flag["enabled"], inside) if flag is not None else None
            if flag is None:
                state = timing["status"]
            elif flag["enabled"] is False:
                state = "disabled"
            elif matched is True:
                state = "configured_window"
            elif matched is False:
                state = "outside_window"
            else:
                state = "calendar_or_switch_unavailable"
            phase, delay = None, None
            if calendar is not None:
                start, end = datetime.fromisoformat(calendar["start"]), datetime.fromisoformat(calendar["end"])
                if not calendar["date_matches"]:
                    phase = "outside_date"
                elif start >= end:
                    phase = "empty_or_reversed_window"
                elif at < start:
                    phase, delay = "before_start", (start - at).total_seconds()
                elif inside:
                    phase = "inside_window"
                else:
                    phase = "after_end"
            states[event_id] = {"state": state, "timing_phase": phase, "seconds_until_start": delay,
                                "configuration_switch": flag, "calendar": timing}
        return status, states

    status, current = project(table)
    prior_status, previous = project(prior) if prior is not None else (None, {})
    events = []
    for event_id in ids:
        now, old = current.get(event_id), previous.get(event_id)
        transition = None
        if status == prior_status == "loaded":
            if old["state"] == "event_missing" and now["state"] != "event_missing":
                transition = "added"
            elif now["state"] == "event_missing" and old["state"] != "event_missing":
                transition = "removed"
            else:
                transition = "unchanged" if old == now else "changed"
        events.append({"event_id": event_id, "change": transition, "current": now, "previous": old})
    return {"scope": "offline_resident_event_plan", "at": at.isoformat(), "status": status,
            "prior_status": prior_status, "events": events}
