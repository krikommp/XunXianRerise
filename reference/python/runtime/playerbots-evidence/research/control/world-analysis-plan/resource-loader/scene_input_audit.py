"""Audit complete mode-0 resource reads once per archived scene directory."""

from collections import Counter

from preload_refresh import _scene_host_route, configured_host_type, load_scene_resource_set, startup_candidates
from scene_catalog import COMPONENT_PATHS, MissingSceneComponent, SceneCatalog
from table_loader import TableManager


def audit_scene_inputs(resources, configuration=None):
    tables = TableManager.load(lambda path: resources.read("mb", path), [123])
    table = tables.table(123)
    catalog = SceneCatalog(resources, tables)
    host = configured_host_type(configuration)
    preload = {row["scene_id"] for row in startup_candidates(table, host)
               if row["native_route"] == "eligible_for_construction"}
    directories = {}
    scene_rows = {}
    for entry in catalog.entries.values():
        scene_id = entry.scene_id
        row = table.row(scene_id)
        route = _scene_host_route(row.cells[37] if len(row.cells) > 37 else None, table.type_code(37), host)
        scene_rows[scene_id] = {"directory": entry.directory, "type": entry.scene_type, "table_line": row.line,
                                "default_preload": scene_id in preload, **route}
        if entry.directory not in directories:
            members = catalog.members(entry.directory)
            definition = {"scene_id": scene_id, "directory": entry.directory, "scene_type": entry.scene_type}
            # Share the mount index while keeping decoded navigation local to one directory.
            reader = SceneCatalog(resources, entries={})
            result = load_scene_resource_set(reader, definition)
            directories[entry.directory] = {
                "scene_ids": [], "members": len(members),
                "fixed_paths": {path: path in members for path in COMPONENT_PATHS.values()},
                "mark_variants": [path for path in members if "/" not in path and path.startswith("mark")
                                  and path.endswith(".xml") and path != COMPONENT_PATHS["mark"]],
                "read": result,
            }
            if COMPONENT_PATHS["mark"] not in members:
                try:
                    reader.load_component(entry.directory, "mark")
                except MissingSceneComponent as exc:
                    directories[entry.directory]["direct_mark_read"] = {"path": exc.path, "status": exc.reason}
                else:
                    directories[entry.directory]["direct_mark_read"] = {"path": COMPONENT_PATHS["mark"], "status": "loaded"}
        directories[entry.directory]["scene_ids"].append(scene_id)
    return {"scope": "offline_mode0_scene_input_audit", "configuration": configuration["entry"] if configuration else None,
            "host_type": host, "scene_table_sources": table.members,
            "directory_statuses": dict(Counter(item["read"]["status"] for item in directories.values())),
            "scenes": scene_rows, "directories": directories}
