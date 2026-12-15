"""Recompute first-dispatch inputs from loaded refresh rows and explicit draws."""

from random import Random

from area_query import add_refresh_templates, marker_at_ordinal
from read_table import parse_float, parse_int
from refresh_marker_navigation import resolve_refresh_marker


def _field(cells, column):
    return cells[column] if column < len(cells) else ""


def _draws(values, name):
    if not isinstance(values, list) or any(type(value) is not int or not 0 <= value <= 0x7fffffff
                                           for value in values):
        raise ValueError(f"{name} must be an array of nonnegative signed 32-bit integers")
    return iter(values)


def _draw_index(draws, length, name):
    value = next(draws, None)
    if value is None:
        raise ValueError(f"{name} is missing a draw")
    return value % length


def _row_dispatch(record, area_id, kind, marker_group, candidate_draws, marker_draws, navigation,
                  direction_draws=None):
    cells = record["raw_fields"]
    result = {"physical_line": record["first_line"], "configured_count_raw": _field(cells, 6), "attempts": []}
    if any(_field(cells, column) for column in (11, 12, 13)):
        return {**result, "status": "time_or_weather_branch"}
    alias = record["marker_alias"]
    object_alias = _field(cells, 1)
    if kind == "npc" and len(object_alias) > 64:
        return {**result, "status": "npc_alias_exceeds_limit"}
    if kind == "npc" and any(ord(character) > 127 for character in object_alias):
        return {**result, "status": "npc_alias_byte_length_unresolved"}
    try:
        count = parse_int(result["configured_count_raw"] or "0")
        random_markers = parse_int(_field(cells, 8) or "0") == 1
        literal_position = kind == "npc" and parse_int(_field(cells, 39) or "0") != 0
        special_candidates = kind == "npc" and parse_int(_field(cells, 40) or "0") > 0
        distance = parse_float(_field(cells, 9) or "0")
    except (ValueError, OverflowError):
        return {**result, "status": "invalid_dispatch_field"}
    if count <= 0:
        return {**result, "status": "nonpositive_count"}
    if alias is None:
        return {**result, "status": "missing_marker_column"}
    points = marker_group(alias)
    if not points and not random_markers:
        return {**result, "status": "no_matching_markers"}
    if special_candidates:
        return {**result, "status": "calendar_seeded_candidates"}
    minimum, maximum = (_field(cells, i).strip() for i in (3, 4))
    if kind == "npc" and minimum and minimum == maximum and minimum.isascii() and minimum.isdecimal() \
            and not _field(cells, 5).strip():
        result["fixed_respawn_seconds"] = int(minimum)
    candidates = record["templates"]["candidates"]
    if any(candidate["id"] is None for candidate in candidates):
        return {**result, "status": "unverified_candidate_vector"}
    cycle = min(len(points), 254)
    for attempt in range(count):
        slot = _draw_index(candidate_draws, len(candidates), "candidate_draws") if candidates else None
        selected = candidates[slot] if slot is not None else None
        if random_markers:
            requested = 254
            ordinal = _draw_index(marker_draws, len(points), "marker_draws") if points else None
        else:
            requested = ordinal = (attempt + 1) % cycle
        marker = marker_at_ordinal(points, ordinal) if ordinal is not None else None
        args = {"area_id": area_id, "template_id": selected["id"] if selected else 0,
                "marker_alias": alias, "marker_index": requested, "distance": distance,
                "object_alias": object_alias or None}
        if kind == "npc":
            args["literal_marker_position"] = literal_position
        direction_draw = None
        if distance > 0 and direction_draws is not None:
            direction_draw = next(direction_draws, None)
            if direction_draw is None:
                raise ValueError("direction_draws is missing a draw")
        result["attempts"].append({
            "candidate_slot": slot, "template_status": selected["status"] if selected else "empty_candidate_column",
            "arguments": args, "selected_marker_ordinal": ordinal, "source_marker": marker,
            "marker_navigation": resolve_refresh_marker(navigation, args, marker, direction_draw=direction_draw),
        })
    return {**result, "status": "dispatch_inputs"}


def first_refresh_dispatch(joined, marker_group, candidate_draws, marker_draws, *, navigation=None,
                           direction_draws=None):
    """Replay the ordinary immediate path. Draws are scoped to the requested rows."""
    candidates = _draws(candidate_draws, "candidate_draws")
    markers = _draws(marker_draws, "marker_draws")
    directions = _draws(direction_draws, "direction_draws") if direction_draws is not None else None
    kind = joined["refresh_kind"]
    scene_id, area_id = joined["scene"]["id"], joined["area"]["id"]
    records = [_row_dispatch(record, area_id, kind, marker_group, candidates, markers, navigation,
                             direction_draws=directions)
               for record in joined["records"]]
    for name, draws in (("candidate_draws", candidates), ("marker_draws", markers), ("direction_draws", directions)):
        if draws is not None and next(draws, None) is not None:
            raise ValueError(f"{name} contains unused draws")
    return {"scope": "offline_first_dispatch_inputs", "scene_id": scene_id, "area_id": area_id,
            "refresh_kind": kind, "refresh_key": joined["refresh_key"], "records": records}


def area_first_refresh(area, main, scene_id, area_id, navigation, objects, doors, seed, *, random=None):
    random = Random(seed) if random is None else random
    draws = iter(lambda: random.randrange(2**31), None)
    routes = []
    for kind in ("npc", "still"):
        route = area.refresh_route(area_id, kind, scene_id=scene_id)
        records = route.pop("rows")
        add_refresh_templates({"refresh_kind": kind, "records": records}, main)
        rows = []
        for record in records:
            raw = record["raw_fields"]
            key = record["refresh_key"]
            row = {"physical_lines": [record["first_line"], record["last_line"]], "refresh_key": key,
                   "configured_count_raw": _field(raw, 6),
                   "time_or_weather_columns": [column for column in (11, 12, 13) if _field(raw, column)]}
            if key is None:
                rows.append({**row, "status": "unverified_refresh_key", "attempts": []})
                continue
            planned = _row_dispatch(record, area_id, kind, lambda alias: area.markers_xml_order(alias, scene_id=scene_id),
                                    draws, draws, navigation, direction_draws=draws)
            dispatch = {"scene_id": scene_id, "area_id": area_id, "refresh_kind": kind, "refresh_key": key}
            attempts = []
            for index, attempt in enumerate(planned["attempts"]):
                try:
                    outcome = objects.initialize_attempt(dispatch, planned, attempt, index, main.manager, doors,
                                                         navigation_bundle=navigation)
                except (LookupError, ValueError) as exc:
                    outcome = {"state": "registration_input_unavailable", "detail": str(exc)}
                receipt = {"state": outcome["state"], "template_id": attempt["arguments"]["template_id"],
                           "marker_ordinal": attempt["selected_marker_ordinal"]}
                if "object" in outcome:
                    receipt["object_id"] = outcome["object"]["object_id"]
                if "navigation" in outcome:
                    receipt["navigation_status"] = outcome["navigation"]["status"]
                if attempt["marker_navigation"].get("positive_distance"):
                    receipt["positive_distance"] = attempt["marker_navigation"]["positive_distance"]
                if "detail" in outcome:
                    receipt["detail"] = outcome["detail"]
                attempts.append(receipt)
            rows.append({**row, "status": planned["status"], "attempts": attempts})
        routes.append({**route, "rows": rows})
    return {"scene_id": scene_id, "area_id": area_id, "seed": seed,
            "draw_source": "offline_seeded", "routes": routes}
