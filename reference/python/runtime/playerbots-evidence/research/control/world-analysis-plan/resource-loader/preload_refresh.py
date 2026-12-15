"""Report the startup host gate and resident refresh inputs for preload scenes."""

import re

from area_query import AreaQueryError, REFRESH_FORMATS, _component, _field, _mark_nodes
from read_table import parse_int, resource_path
from scene_catalog import InvalidSceneComponent, MissingSceneComponent, SceneCatalog, SceneEntry
from table_loader import AmbiguousRow, MissingRow
from world_data import TableSet


def _integer(raw):
    try:
        return parse_int(raw)
    except ValueError:
        return None


def configured_host_type(configuration):
    if configuration is None:
        return {"status": "configuration_unavailable"}
    settings = configuration["server_type_settings"]
    indices = configuration["server_index_settings"]
    server_type = 0 if not settings else _integer(settings[0]["value"]) if len(settings) == 1 else None
    server_index = _integer(indices[0]["value"]) if len(indices) == 1 else None
    if server_type is None:
        status = "server_type_unresolved"
    elif server_type > 0 and server_index is None:
        status = "server_index_unresolved"
    elif server_type > 0 and server_type != server_index:
        status = "server_index_mismatch"
    else:
        status = "known"
    return {"status": status, "value": server_type, "server_index": server_index,
            "source": "default_zero" if not settings else "ServerSet.iSvrType"}


def _native_integer(raw, type_code):
    if raw is None:
        return 0, "missing_column"
    if raw == "":
        return 0, "empty_cell"
    if type_code not in (0, 3):
        return 0, "incompatible_type"
    prefix = re.match(r"[ \t\n\r\f\v]*([+-]?[0-9]+)", raw)
    value = _integer(prefix[1]) if prefix else 0
    return value, "outside_verified_range" if value is None else "read"


def _scene_host_route(raw, type_code, host):
    required, status = _native_integer(raw, type_code)
    route = "host_gate_unresolved"
    if host["status"] == "known" and required is not None:
        route = "eligible_for_construction" if host["value"] == required else "skipped_host_type"
    return {"required_host_type_raw": raw, "required_host_type": required, "host_column_status": status,
            "native_route": route}


def startup_candidates(table, host):
    """Yield native candidate rows in table order, including any repeated scene keys."""
    for row_index, row in enumerate(table.records):
        scene_type, _ = _native_integer(_field(row.cells, 3), table.type_code(3))
        if scene_type not in (1, 33):
            continue
        raw_id = _field(row.cells, 1)
        yield {"scene_row": row.line, "scene_row_index": row_index, "scene_table_path": row.path,
               "scene_id": _integer(raw_id or ""), "scene_type": scene_type,
               "directory": _field(row.cells, 0), **_scene_host_route(_field(row.cells, 37), table.type_code(37), host)}


def load_scene_resource_set(catalog, candidate, retain=None):
    attempts = []
    try:
        directory = resource_path(candidate["directory"] or "")
    except ValueError as exc:
        return {"status": "invalid_directory", "detail": str(exc), "attempts": attempts}
    entry = SceneEntry(candidate["scene_id"], directory, candidate["scene_type"])
    try:
        navigation = catalog.load_navigation(entry, attempts=attempts)
        mark = catalog.load_component(entry.directory, "mark")
        try:
            _mark_nodes(mark, f"{entry.directory}/mark.xml")
        except AreaQueryError as exc:
            raise InvalidSceneComponent(entry.scene_id, entry.directory, "mark.xml", str(exc)) from exc
    except (MissingSceneComponent, InvalidSceneComponent) as exc:
        reason = exc.reason if isinstance(exc, MissingSceneComponent) else "invalid_component"
        if exc.path == "mark.xml":
            attempts.append({"path": exc.path, "status": reason})
        native_assert = exc.path in ("area/recttree.drt", "area/relation.dar") and reason in (
            "missing_component", "missing_directory")
        status = ("native_missing_resource_assertion"
                  if native_assert
                  else "resource_load_failed")
        return {"status": status, "path": exc.path, "reason": reason, "attempts": attempts}
    key = ("scn", f"{entry.directory}/mark.xml")
    attempts.append({"path": "mark.xml", "status": "loaded", "source": dict(catalog.sources[key])})
    if retain is not None:
        retain(candidate, navigation, mark, {key: catalog.sources[key]}, len(catalog.members(directory)), attempts)
    return {"status": "resources_loaded", "attempts": attempts, "navigation_requests": navigation.requests}


def load_routed_preload(resources, tables, host, *, retain=None):
    report = {"scope": "offline_configured_preload_resources", "host_type": host, "candidates": []}
    if host["status"] != "known":
        return {**report, "status": "host_configuration_rejected" if host["status"] == "server_index_mismatch"
                else "host_configuration_unresolved"}
    table = tables.manager.tables.get(123)
    if table is None or not table.members or tables.missing_members.get(123):
        return {**report, "status": "scene_table_unavailable"}
    report["scene_table_members"] = table.members
    catalog = SceneCatalog(resources, entries={})
    status = "resources_loaded"
    for candidate in startup_candidates(table, host):
        route = candidate["native_route"]
        if status == "native_missing_resource_assertion":
            resource_load = {"status": "not_reached"}
        elif route != "eligible_for_construction":
            resource_load = {"status": "skipped" if route == "skipped_host_type" else "unresolved"}
            if route == "host_gate_unresolved" and status == "resources_loaded":
                status = "routing_unresolved"
        else:
            resource_load = load_scene_resource_set(catalog, candidate, retain)
            if resource_load["status"] == "native_missing_resource_assertion":
                status = resource_load["status"]
            elif resource_load["status"] != "resources_loaded":
                status = "resource_load_failed"
        report["candidates"].append({**candidate, "resource_load": resource_load})
    return {**report, "status": status}


def project_preload_scripts(report, tables, load_sources):
    from startup_scripts import preload_script_requests

    if "scene_table_members" not in report:
        return
    loaded = [row for row in report["candidates"] if row["resource_load"]["status"] == "resources_loaded"]
    preload_returns = (report["status"] != "native_missing_resource_assertion"
                       and all(row["native_route"] != "host_gate_unresolved" for row in report["candidates"]))
    scripts, sources, errors = load_sources() if loaded or preload_returns else ({}, {}, {})
    report["script_requests"] = preload_script_requests(tables, scripts, sources, loaded,
                                                         preload_returns=preload_returns)
    if errors:
        report["script_requests"]["source_errors"] = errors
    return scripts, sources


def configured_preload_report(mount, configuration, *, include_script_requests=False, include_scene_timer=False,
                              include_scene_timer_state=False, include_scene_player_entry=False,
                              include_script_dependencies=False):
    host = configured_host_type(configuration)
    if host["status"] != "known":
        return load_routed_preload(None, None, host)
    with mount as resources:
        include_script_requests = include_script_requests or include_script_dependencies
        table_ids = (123, 121, 149) if include_script_requests else (123,)
        if include_scene_player_entry:
            table_ids = (*table_ids, 23)
        tables = TableSet.load(resources, "mb", table_ids)
        report = load_routed_preload(resources, tables, host)
        if include_script_requests and "scene_table_members" in report:
            from functools import partial
            from world_data import load_script_sources

            scripts, sources = project_preload_scripts(report, tables, partial(load_script_sources, resources))
            if include_script_dependencies:
                from startup_script_dependencies import startup_script_dependencies

                report["script_dependencies"] = startup_script_dependencies(
                    report["script_requests"], scripts, sources, visible_paths=set(resources.names("script")))
            if include_scene_timer or include_scene_timer_state or include_scene_player_entry:
                from startup_scene_timer import scene_timer_input

                report["scene_timer_input"] = scene_timer_input(report, scripts)
            if include_scene_timer_state or include_scene_player_entry:
                from scene_timer_state_fixture import scene_timer_state_input

                report["scene_timer_state_input"] = scene_timer_state_input(report["scene_timer_input"], scripts)
            if include_scene_player_entry:
                from scene_player_entry_fixture import scene_player_entry_input

                report["scene_player_entry_input"] = scene_player_entry_input(tables, scripts, sources,
                                                                              report["scene_timer_state_input"])
    return report


def _refresh_file(world, kind, alias, marker_counts):
    prefix, _ = REFRESH_FORMATS[kind]
    try:
        name = _component(alias, "area alias")
    except AreaQueryError:
        return {"status": "invalid_area_alias"}
    path = f"{prefix}/{name}.txt"
    logical = f"mb/{path}"
    result = {"logical_path": logical}
    source = world.named_refresh_sources.get(path)
    if source is not None:
        result["source"] = source
    if logical in world.errors:
        return {**result, "status": "read_error", "detail": world.errors[logical]}
    if source is None:
        return {**result, "status": "missing"}
    if path not in world.refresh:
        return {**result, "status": "empty_file" if not source["size_bytes"] else "unsupported_header"}
    table = world.refresh[path]
    rows = []
    records = sorted((row.first_line, key, row) for key, group in table.by_id.items() for row in group)
    for line, key, row in records:
        templates, marker = _field(row.cells, 2), _field(row.cells, 7)
        candidates = [_integer(token) for token in templates.split("*")] if templates else []
        rows.append({"physical_line": line, "key": key, "templates_raw": templates, "candidates": candidates,
                     "count_raw": _field(row.cells, 6), "marker_alias": marker,
                     "matching_markers": marker_counts(marker) if marker_counts is not None and marker is not None else None})
    return {**result, "status": "present", "keyed_records": len(rows),
            "candidate_occurrences": sum(len(row["candidates"]) for row in rows), "rows": rows}


def _copy_scene_timing(world):
    table = world.main.manager.tables.get(23)
    if table is None or not table.members or world.main.missing_members.get(23):
        return {"status": "table_unavailable"}
    try:
        row = table.row(105)
    except MissingRow:
        return {"status": "missing_row_default", "milliseconds": 0}
    except AmbiguousRow:
        return {"status": "ambiguous_row"}
    raw = _field(row.cells, 1)
    value = _integer(raw or "0")
    if value is None or not -(2**31) <= value * 1000 < 2**31:
        return {"status": "unverified_value", "raw": raw}
    return {"status": "loaded", "path": row.path, "line": row.line, "raw": raw, "milliseconds": value * 1000}


def preload_refresh_report(snapshot, scene_ids, configuration):
    world = snapshot.data
    host = configured_host_type(configuration)
    report = {"scope": "offline_preload_resource_inputs", "host_type": host, "scenes": []}
    for scene_id in dict.fromkeys(scene_ids):
        scene = snapshot.scenes[scene_id]
        areas = scene.business_areas
        if areas is None:
            report["scenes"].append({"scene_id": scene_id, "status": "area_mapping_unavailable"})
            continue
        table = world.main.manager.tables[123]
        route = _scene_host_route(_field(areas.scene_row.cells, 37), table.type_code(37), host)
        mark_status = "unavailable"
        count_markers = None
        if "mark" in scene.components:
            try:
                count_markers = scene.prepare_queries(world).marker_count
            except AreaQueryError:
                mark_status = "invalid_layout"
            else:
                mark_status = "loaded"
        regions = []
        for area_id, row in areas.registered:
            alias = _field(row.cells, 2)
            regions.append({"area_id": area_id, "physical_line": row.line, "alias": alias,
                            "refresh": {kind: _refresh_file(world, kind, alias, count_markers)
                                        for kind in REFRESH_FORMATS}})
        item = {"scene_id": scene_id, "scene_type": scene.entry.scene_type, "directory": scene.entry.directory,
                "scene_row": areas.scene_row.line, **route,
                "navigation": "loaded" if scene.navigation is not None else "unavailable",
                "marker_status": mark_status, "marker_source": next(iter(scene.mark_source.values()), None),
                "original_area_ids": areas.original_ids, "effective_area_ids": areas.effective_ids,
                "missing_area_ids": areas.missing, "areas": regions}
        if scene.entry.scene_type == 33:
            item["copy_scene_timing"] = _copy_scene_timing(world)
        report["scenes"].append(item)
    return report
