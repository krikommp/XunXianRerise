"""Combine resident event configuration, calendar and participation inputs."""

from world_event_schedule import condition_match, configured_flag, world_event_schedule_report
from world_event_scripts import EVENT_TABLE, world_event_script_report


def world_event_state_report(world, event_ids=(), *, at):
    """Show configured conditions at a local civil time using one loaded snapshot."""
    selected = tuple(event_ids)
    calendar = world_event_schedule_report(world.dynamic, selected, at=at)
    participation = world_event_script_report(world, selected)
    result = {"scope": "offline_world_event_state_inputs", "at": calendar["at"], "runtime_state_observed": False,
              "tables": participation["tables"],
              "calendar_status": calendar["status"], "participation_status": participation["status"],
              "events": [], "summary": {}}
    if calendar["status"] != "loaded" or participation["status"] != "loaded":
        return {**result, "status": "event_inputs_unavailable"}

    table = world.dynamic.manager.table(EVENT_TABLE)
    events = result["events"]
    for timing, route in zip(calendar["events"], participation["events"], strict=True):
        event_id = timing["event_id"]
        if event_id != route["event_id"]:
            raise ValueError("event report identities differ")
        event = {"event_id": event_id, "calendar": timing, "join_inputs": route}
        if "source" in timing:
            configured = configured_flag(table, event_id)
            evaluation = timing.get("evaluation", {})
            event["configuration_switch"] = configured
            event["checks"] = {"enabled_and_date_match": condition_match(configured["enabled"], evaluation.get("date_matches")),
                               "enabled_and_schedule_match": condition_match(configured["enabled"],
                                                                              evaluation.get("inside_schedule"))}
        events.append(event)
    result["summary"] = {
        "events": len(events),
        "enabled": sum(event.get("configuration_switch", {}).get("enabled") is True for event in events),
        "inside_schedule": sum(event["calendar"].get("evaluation", {}).get("inside_schedule") is True for event in events),
        "enabled_and_date_match": sum(event.get("checks", {}).get("enabled_and_date_match") is True for event in events),
        "enabled_and_schedule_match": sum(event.get("checks", {}).get("enabled_and_schedule_match") is True for event in events),
    }
    return {**result, "status": "loaded"}
