"""Inspect world resources or verify every mounted member against a frozen catalog."""

import argparse
import csv
from datetime import datetime
import hashlib
import json
import math
import struct
import sys
import zlib
from collections import Counter
from dataclasses import asdict
from functools import partial
from pathlib import Path
from xml.etree.ElementTree import ParseError

from resource_mount import WorldResources
from configured_world import SERVICE_ENTRIES, WORLD_ENTRIES

if Path(__file__).is_file():
    plan = Path(__file__).resolve().parent.parent
    sys.path[:0] = [str(plan / name) for name in ("area-entry-registration", "area-resource-query")]
from area_entry import add_arguments as add_area_entry_arguments, run_query as query_area_entry


NAMESPACES = ("mb", "dynamicmb", "dynamicpack", "script", "scn")
RESOURCE_ERRORS = (OSError, ValueError, LookupError, csv.Error, struct.error, zlib.error, ParseError)


def parse_resource(namespace, path, data):
    if namespace == "scn":
        from scene_resources import parse_scene_resource
        return parse_scene_resource(path, data)
    from text_resources import parse_text_resource
    return parse_text_resource(namespace, path, data)


def catalog_rows(directory, name):
    with (directory / name).open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream, delimiter="\t", quoting=csv.QUOTE_NONE)


def expected_members(directory):
    """Build expected mounted views from the independent inventory, loose entries last."""
    members = {name: {} for name in NAMESPACES}
    pack_sources = {"归档主表": "mb", "归档动态目录包": "dynamicpack"}
    # The version ledger includes binary members also omitted by the game-table TSV.
    for row in catalog_rows(directory, "version-diff.tsv"):
        namespace = pack_sources.get(row["相对历史主表的对照来源"])
        if namespace and row["对照条目SHA256"]:
            members[namespace][row["包内路径"]] = row["对照条目SHA256"]
    for row in catalog_rows(directory, "script-files.tsv"):
        if row["来源"] == "归档脚本包":
            members["script"][row["脚本相对路径"]] = row["SHA256"]
    for row in catalog_rows(directory, "archive-resources.tsv"):
        path = row["TTYGZS相对路径"]
        if path == "dynamicmb/mb.dpk":
            continue
        for prefix, namespace in (("mb/", "mb"), ("dynamicmb/", "dynamicmb"),
                                  ("script/", "script"), ("resource/scn/", "scn")):
            if path.startswith(prefix):
                members[namespace][path[len(prefix):]] = row["SHA256"]
                break
    return members


def verify(resources, namespaces, reference):
    report = {}
    for namespace in namespaces:
        paths = sorted(resources.names(namespace))
        expected = None if reference is None else reference[namespace]
        issues = []
        if expected is not None:
            for path in sorted(expected.keys() - set(paths)):
                issues.append({"path": path, "error": "missing from mount"})
        statuses, kinds, sources = Counter(), Counter(), Counter()
        read_count = 0
        byte_count = 0
        checked = 0
        inventory_hash = hashlib.sha256()
        partial = []
        for path in paths:
            try:
                entry = resources.read(namespace, path)
                digest = hashlib.sha256(entry.data).hexdigest()
                read_count += 1
                byte_count += len(entry.data)
                sources[entry.source] += 1
                inventory_hash.update(path.encode("utf-8") + b"\0" + bytes.fromhex(digest))
                if expected is not None:
                    if digest == expected.get(path):
                        checked += 1
                    else:
                        issues.append({"path": path, "error": "unexpected member or hash mismatch",
                                       "actual": digest, "expected": expected.get(path)})
                record = parse_resource(namespace, path, entry.data)
                status = record["status"]
                if status not in {"parsed", "partial", "raw"}:
                    raise ValueError(f"unrecognized parse status: {status}")
                statuses[status] += 1
                kinds[record["kind"]] += 1
                if status != "parsed":
                    partial.append({"path": path, "kind": record["kind"], "status": status})
            except RESOURCE_ERRORS as exc:
                issues.append({"path": path, "error": str(exc)})
        report[namespace] = {
            "listed": len(paths), "files_read_and_hashed": read_count, "uncompressed_bytes": byte_count,
            "sources": dict(sources),
            "parse_status": dict(statuses), "kinds": dict(kinds),
            "catalog_hash_matches": checked if expected is not None else None,
            "paths_and_hashes_sha256": inventory_hash.hexdigest(),
            "partial_or_raw": partial, "issues": issues,
        }
    return report


def boot_world(args, parser):
    from item_categories import ITEM_TABLE
    from method_groups import METHOD_GROUP_INPUTS, METHOD_UNIT_INPUTS
    from pet_workshop import PET_WORKSHOP_TABLE
    from scene_areas import AREA_TABLE, SCENE_TABLE
    from area_weather_inputs import ADMIN_TABLE
    from passive_groups import PASSIVE_GROUP_INPUTS
    from merchant_startup import MERCHANT_INPUT_TABLES
    from text_resources import DEFAULT_CHARACTER_ENCODING
    from world_snapshot import WorldSnapshot
    from area_query import REFRESH_TEMPLATE_TABLES

    queries, points, method_queries = [], [], []
    try:
        for scene_id, area_id, kind, key in args.query:
            if kind not in ("npc", "still"):
                parser.error("--query KIND must be npc or still")
            queries.append((int(scene_id), int(area_id), kind, int(key)))
        for scene_id, alias, index in args.point:
            points.append((int(scene_id), alias, int(index)))
        method_queries = [(int(group_id), int(ordinal)) for group_id, ordinal in args.method_group]
    except ValueError:
        parser.error("scene and area IDs, refresh keys, point indices, and method group keys must be integers")
    query_ids = [scene_id for scene_id, *_ in queries + points]
    with_scenes = args.scene_id or args.preload_scenes or args.preload_refresh or query_ids
    if args.component and not with_scenes:
        parser.error("--component needs at least one scene selection")
    if args.navigation and not with_scenes:
        parser.error("boot --navigation needs at least one scene selection")
    if args.refresh_templates and not queries:
        parser.error("boot --refresh-templates requires --query")
    if args.interlocution_year is not None and not 1 <= args.interlocution_year <= 9999:
        parser.error("boot --interlocution-year must be a calendar year from 1 through 9999")
    namespaces = ("mb", "dynamicmb", "script", "scn") if with_scenes or args.configured_preload else ("mb", "dynamicmb", "script")
    configuration = None
    preload_host = None
    if args.service is not None and not args.from_config:
        parser.error("boot --service requires --from-config")
    if args.configured_preload and not args.from_config:
        parser.error("boot --configured-preload requires --from-config")
    if args.from_config:
        from configured_world import open_configured_world
        mount, configuration = open_configured_world(args.input, namespaces, service=args.service or "world")
    else:
        mount = WorldResources(args.input, namespaces)
    if args.configured_preload:
        from preload_refresh import configured_host_type, load_routed_preload

        preload_host = configured_host_type(configuration)
        if preload_host["status"] != "known":
            result = {"configuration": configuration, "configured_preload": load_routed_preload(None, None, preload_host)}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            raise SystemExit(1)
    main_ids = args.main_id
    if main_ids is not None and args.refresh_templates:
        main_ids = [*main_ids, *REFRESH_TEMPLATE_TABLES]
    if main_ids is not None and args.preload_refresh:
        main_ids = [*main_ids, 23]
    if main_ids is not None and args.item_category:
        main_ids = [*main_ids, ITEM_TABLE]
    if main_ids is not None and args.scene_areas:
        main_ids = [*main_ids, SCENE_TABLE, AREA_TABLE]
    if main_ids is not None and args.area_weather:
        main_ids = [*main_ids, SCENE_TABLE, AREA_TABLE, ADMIN_TABLE]
    if main_ids is not None and args.passive_group:
        main_ids = [*main_ids, *PASSIVE_GROUP_INPUTS]
    if main_ids is not None and args.merchant:
        main_ids = [*main_ids, *MERCHANT_INPUT_TABLES]
    if main_ids is not None and args.script_startup:
        from startup_scripts import TABLE_ID
        main_ids = [*main_ids, SCENE_TABLE, TABLE_ID]
    if main_ids is not None and (method_queries or args.method_id):
        main_ids = [*main_ids, *METHOD_GROUP_INPUTS, *METHOD_UNIT_INPUTS]
    if main_ids is not None and args.method_unit:
        main_ids = [*main_ids, *METHOD_UNIT_INPUTS]
    if main_ids is not None and args.pet_workshop:
        main_ids = [*main_ids, PET_WORKSHOP_TABLE]
    components = args.component or ("mark", "height")
    if args.preload_refresh:
        components = (*components, "mark")
    with mount as resources:
        snapshot = WorldSnapshot.load(resources, scene_ids=args.scene_id, preload=args.preload_scenes,
                                      preload_ids=args.preload_refresh, components=components, query_scene_ids=query_ids,
                                      main_ids=main_ids, dynamic_ids=args.dynamic_id,
                                      navigation=args.navigation or bool(args.preload_refresh),
                                      preload_host=preload_host,
                                      interlocution_year=args.interlocution_year,
                                      character_encoding=(configuration["character_encoding"] if configuration
                                                          else DEFAULT_CHARACTER_ENCODING))

    world = snapshot.data
    result = world.summary()
    if args.script_startup:
        from startup_scripts import startup_script_report
        result["script_startup"] = startup_script_report(world)
    result["startup_characters"] = snapshot.startup_characters.summary()
    result["startup_locale"] = snapshot.startup_locale
    result["interlocution"] = snapshot.interlocution.summary()
    result["interlocution"]["secondary"] = snapshot.interlocution_secondary
    result["startup_word_lists"] = {name: item.summary() for name, item in snapshot.startup_word_lists.items()}
    result["startup_word_lists"]["dynamic"]["switch"] = snapshot.startup_dynamic_word_switch
    item_index = world.item_categories
    result["item_categories"] = (item_index.summary() if item_index is not None
                                 else {"status": "table_unavailable", "table_id": ITEM_TABLE})
    if args.item_category:
        result["item_categories"]["queries"] = [
            {"category": category, "candidates": [
                {"item_id": candidate.item_id, "path": candidate.row.path, "line": candidate.row.line}
                for candidate in (item_index.candidates(category) if item_index else ())]}
            for category in args.item_category
        ]
    area_index = world.scene_areas
    result["scene_areas"] = area_index.summary() if area_index is not None else {"status": "tables_unavailable"}
    if args.scene_areas:
        records = area_index.scenes if area_index is not None else {}
        result["scene_areas"]["queries"] = [
            records[scene_id].detail() if scene_id in records else {"scene_id": scene_id, "status": "scene_unavailable"}
            for scene_id in args.scene_areas
        ]
    if args.area_weather:
        result["area_weather"] = [world.area_weather.query(scene_id) for scene_id in args.area_weather]
    if args.passive_group:
        groups = world.passive_groups
        result["passive_groups"] = {**groups.summary(), "queries": [groups.query(key) for key in args.passive_group]}
    if args.merchant:
        merchants = world.merchants
        result["merchants"] = {**merchants.summary(), "sources": {
            key: {"status": source.status, "members": [dict(member) for member in source.members],
                  "missing_members": source.missing_members}
            for key, source in merchants.sources.items()
        }, "queries": [
            asdict(entry) if (entry := merchants.query(key)) is not None
            else {"merchant_id": key, "status": "not_registered"} for key in args.merchant
        ]}
    methods = world.method_groups
    result["method_groups"] = methods.summary() if methods is not None else {"status": "tables_unavailable"}
    if method_queries:
        result["method_groups"]["queries"] = [
            methods.query(group, ordinal) if methods is not None else
            {"group_id": group, "ordinal": ordinal, "status": "tables_unavailable"}
            for group, ordinal in method_queries
        ]
    if args.method_id:
        result["method_groups"]["method_queries"] = [
            methods.query_method(method_id) if methods is not None else
            {"method_id": method_id, "status": "tables_unavailable"}
            for method_id in args.method_id
        ]
    units = world.method_units
    result["method_units"] = units.summary() if units is not None else {"status": "tables_unavailable"}
    if args.method_unit:
        result["method_units"]["queries"] = [
            units.query(unit_id) if units is not None else {"unit_id": unit_id, "status": "tables_unavailable"}
            for unit_id in args.method_unit
        ]
    workshop = world.pet_workshop
    result["pet_workshop"] = workshop.summary() if workshop is not None else {"status": "table_unavailable"}
    if args.pet_workshop:
        result["pet_workshop"]["queries"] = [
            workshop.query(key) if workshop is not None else {"workshop_id": key, "status": "table_unavailable"}
            for key in args.pet_workshop
        ]
    if configuration is not None:
        result["configuration"] = configuration
    if with_scenes:
        result["scenes"] = {key: loaded.summary() for key, loaded in snapshot.scenes.items()}
    if args.preload_refresh:
        from preload_refresh import preload_refresh_report

        result["preload_refresh"] = preload_refresh_report(snapshot, args.preload_refresh, configuration)
    failed = any(scene.navigation_error or scene.component_errors for scene in snapshot.scenes.values())
    if (preload := snapshot.configured_preload) is not None:
        result["configured_preload"] = preload
        failed |= (preload["status"] != "resources_loaded"
                   or preload["script_requests"]["state"] != "collected")
    startup_text = [snapshot.startup_characters, *snapshot.startup_word_lists.values()]
    if any(item.status in ("read_error", "no_characters", "no_words", "unsupported_encoding") for item in startup_text):
        failed = True
    query = partial(snapshot.query, include_templates=args.refresh_templates)
    for name, requests, lookup in (("queries", queries, query), ("points", points, snapshot.point)):
        if not requests:
            continue
        result[name] = []
        for request in requests:
            try:
                result[name].append(lookup(*request))
            except RESOURCE_ERRORS as exc:
                failed = True
                result[name].append({"request": request, "error": getattr(exc, "code", type(exc).__name__),
                                     "detail": str(exc)})
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    if failed or world.errors or world.main.errors or world.dynamic.errors or world.unresolved_includes:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="server archive, unpacked TTYGZS directory, or input file for the command")
    commands = parser.add_subparsers(dest="command", required=True)
    config = commands.add_parser("config", help="read launcher configuration in a full recovery archive or unpacked payload")
    config.add_argument("--service", choices=SERVICE_ENTRIES, default="world")
    static_services = commands.add_parser("service-resources", help="audit management, gateway, backend and organization inputs")
    static_services.add_argument("--service", choices=("gms", "gateway", "backend", "org"), action="append",
                                 help="select one or more services (default: all)")
    schema_audit = commands.add_parser("database-schema", help="read table definitions from the recovery database dump")
    schema_audit.add_argument("--database", help="select one database name")
    schema_audit.add_argument("--table", help="select one table name")
    inventory = commands.add_parser("player-inventory", help="read saved item records from a version-11 AUTO stream")
    inventory.add_argument("--frame-bounded", action="store_true",
                           help="allow end of file at a record boundary for a length-delimited database blob")
    starter = commands.add_parser("starter-inventory", help="inspect configured starter grants and their planned positions")
    starter.add_argument("--model", required=True, type=int)
    starter.add_argument("--career", type=int, help="select a career, or include every configured career")
    startup_preload = commands.add_parser("startup-preload", help="load startup scene resources for the configured world line")
    startup_preload.add_argument("--service", choices=WORLD_ENTRIES, default="world")
    startup_preload.add_argument("--script-requests", action="store_true",
                                 help="inspect scene and area startup script requests for loaded scenes")
    startup_preload.add_argument("--script-dependencies", action="store_true",
                                 help="audit recursive source dependencies for configured startup requests")
    script_inventory = commands.add_parser("script-source-inventory", help="audit effective scripts, includes and source overlays")
    script_inventory.add_argument("--from-config", action="store_true", help="select the world root from launcher configuration")
    script_inventory.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
    script_inventory.add_argument("--entry", help="project include opens for one exact script path")
    script_inventory.add_argument("--define", action="append", default=[],
                                  help="initial macro name for --entry; repeat for multiple names")
    script_vm_audit = commands.add_parser("script-vm-audit", help="preprocess and parse every .c script via PixelScript VM")
    script_vm_audit.add_argument("--from-config", action="store_true",
                                 help="select the world root using launcher configuration")
    script_vm_audit.add_argument("--service", choices=WORLD_ENTRIES,
                                 help="select the launcher configuration (requires --from-config)")
    mark_inventory = commands.add_parser("mark-region-inventory", help="audit fixed scene mark files and area links")
    mark_inventory.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    mark_inventory.add_argument("--service", choices=WORLD_ENTRIES, help="select the launcher configuration (requires --from-config)")
    scene_audit = commands.add_parser("scene-input-audit", help="check mode-0 scene input reads and source gaps")
    scene_audit.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    scene_audit.add_argument("--service", choices=WORLD_ENTRIES, help="select the launcher configuration (requires --from-config)")
    mesh_audit = commands.add_parser("mesh-logic-inventory", help="list DNM face records and their mode-0 references")
    mesh_audit.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    mesh_audit.add_argument("--service", choices=WORLD_ENTRIES, help="select the launcher configuration (requires --from-config)")
    startup_preload.add_argument("--script-dispatch-fixture", action="store_true",
                                 help="replay startup request ordering with synthetic engine results")
    startup_preload.add_argument("--compiled-area-callback-fixture", action="store_true",
                                 help="compile and call a fixed original two-integer callback for one archived area request")
    startup_preload.add_argument("--scene-timer-fixture", action="store_true",
                                 help="read the scene 71 timer request and replay it using a fixture clock")
    startup_preload.add_argument("--scene-timer-state-fixture", action="store_true",
                                 help="replay the scene 71 timer write against a synthetic scene index")
    startup_preload.add_argument("--scene-player-entry-fixture", action="store_true",
                                 help="read and replay the guarded delayed scene 71 player-entry callback")
    listing = commands.add_parser("list", help="list available paths in one namespace")
    listing.add_argument("namespace", choices=NAMESPACES)
    listing.add_argument("--prefix", default="")
    inspect = commands.add_parser("inspect", help="read and parse a resource")
    inspect.add_argument("namespace", choices=NAMESPACES)
    inspect.add_argument("path")
    table = commands.add_parser("table", help="read one raw and typed cell by table ID, row key, and zero-based column")
    table.add_argument("namespace", choices=("mb", "dynamicmb"))
    table.add_argument("table_id", type=int)
    table.add_argument("key", type=int)
    table.add_argument("column", type=int)
    table_info = commands.add_parser("table-info", help="show a table's registration, loaded members and missing paths")
    table_info.add_argument("namespace", choices=("mb", "dynamicmb"))
    table_info.add_argument("table_ids", type=int, nargs="+")
    table_info.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    table_info.add_argument("--service", choices=WORLD_ENTRIES, help="select the launcher configuration (requires --from-config)")
    table_export = commands.add_parser("table-export", help="stream parsed tables and source metadata as UTF-8 JSON Lines")
    table_export.add_argument("--namespace", choices=("mb", "dynamicmb"), action="append",
                              help="select namespaces (default: both)")
    table_export.add_argument("--table-id", action="append", type=int, default=[],
                              help="restrict a single selected namespace to these table IDs")
    table_export.add_argument("--from-config", action="store_true", help="select the world root from launcher configuration")
    table_export.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
    refresh_audit = commands.add_parser("refresh-template-audit", help="audit all NPC and still refresh template references")
    refresh_audit.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    refresh_audit.add_argument("--service", choices=WORLD_ENTRIES, help="select the launcher configuration (requires --from-config)")
    travel = commands.add_parser("travel-resource-index", help="read travel paths, ordered links and scene resources")
    travel.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    travel.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
    event_scripts = commands.add_parser("world-event-scripts", help="resolve world-event script references by callback phase")
    event_scripts.add_argument("--phase", choices=("join", "begin", "step", "end"), default="join",
                               help="callback path to inspect (default: join)")
    event_scripts.add_argument("--event-id", type=int, action="append", default=[],
                               help="restrict to one event ID; repeat as needed")
    event_scripts.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    event_scripts.add_argument("--service", choices=WORLD_ENTRIES, help="select the launcher configuration (requires --from-config)")
    for name, help_text in (
        ("world-event-end-index", "index physical type-3 event rows and their end-slot inputs"),
        ("world-event-phase-index", "index type-3 event callback and periodic interval inputs"),
        ("world-event-notice-index", "read type-3 event notice candidates and their configured scope"),
    ):
        event_index = commands.add_parser(name, help=help_text)
        event_index.add_argument("--event-id", type=int, action="append", default=[])
        event_index.add_argument("--from-config", action="store_true", help="select the world root from launcher configuration")
        event_index.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
        if name == "world-event-notice-index":
            event_index.add_argument("--client-root", type=Path,
                                     help="optionally resolve notice text from the local client's table 28")
    event_schedule = commands.add_parser("world-event-schedule", help="decode world-event calendar and time inputs")
    event_schedule.add_argument("--event-id", type=int, action="append", default=[],
                                 help="restrict to one event ID; repeat as needed")
    event_schedule.add_argument("--at", type=datetime.fromisoformat, metavar="LOCAL_DATETIME",
                                 help="compare resources to a local date and time without a time zone")
    event_schedule.add_argument("--from-config", action="store_true",
                                 help="select the world root using launcher configuration")
    event_schedule.add_argument("--service", choices=WORLD_ENTRIES,
                                 help="select the launcher configuration (requires --from-config)")
    event_state = commands.add_parser("world-event-state", help="compare configured event eligibility and participation inputs")
    event_state.add_argument("--at", type=datetime.fromisoformat, metavar="LOCAL_DATETIME", required=True,
                             help="compare resources to a local date and time without a time zone")
    event_state.add_argument("--event-id", type=int, action="append", default=[],
                             help="restrict to one event ID; repeat as needed")
    event_state.add_argument("--from-config", action="store_true",
                             help="select the world root using launcher configuration")
    event_state.add_argument("--service", choices=WORLD_ENTRIES,
                             help="select the launcher configuration (requires --from-config)")
    event_reload = commands.add_parser("world-event-reload", help="check offline replacements for the loose world event table")
    event_reload.add_argument("--candidate", type=Path, action="append", default=[],
                              help="replacement file to check in order; repeat for multiple checks")
    event_reload.add_argument("--event-id", type=int, action="append", default=[], help="report the event switch at this key")
    event_reload.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    event_reload.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
    scene = commands.add_parser("scene", help="resolve a scene ID via table 123 and load its data")
    selection = scene.add_mutually_exclusive_group(required=True)
    selection.add_argument("--id", type=int, help="load the named map and terrain resources for this ID")
    selection.add_argument("--preload-candidates", action="store_true", help="list the entries selected by scene type")
    position = scene.add_mutually_exclusive_group()
    position.add_argument("--height-at", nargs=2, type=float, metavar=("X", "Z"),
                          help="read terrain height at the supplied scene coordinate")
    position.add_argument("--at-mark", nargs=2, metavar=("ALIAS", "INDEX"),
                          help="read a mark by zero-based ordinal and sample terrain below its X/Z")
    position.add_argument("--navigation", action="store_true",
                          help="load the mode-0 terrain, rectangles, listed meshes and relations in order")
    position.add_argument("--mesh-doors", metavar="MESH_ID",
                          help="read archived door records of an explicitly selected DNM")
    scene_report = commands.add_parser("scene-resource-report", help="describe loaded scene resources and selected records")
    scene_report.add_argument("scene_id", type=int)
    scene_report.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    scene_report.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
    scene_report.add_argument("--height-cell", nargs=2, type=int, action="append", default=[], metavar=("X", "Z"))
    scene_report.add_argument("--height-at", nargs=2, type=float, action="append", default=[], metavar=("X", "Z"))
    scene_report.add_argument("--rect-node", type=int, action="append", default=[])
    scene_report.add_argument("--mesh-face", nargs=2, action="append", default=[], metavar=("MESH_ID", "FACE_INDEX"))
    scene_report.add_argument("--relation", type=int, action="append", default=[])
    scene_report.add_argument("--bind-relations", action="store_true",
                              help="resolve relation endpoints against the loaded navigation components")
    scene_report.add_argument("--mark-node", type=int, action="append", default=[])
    scene_bindings = commands.add_parser("scene-relation-bindings", help="resolve navigation references even with missing members")
    scene_bindings.add_argument("scene_id", type=int)
    scene_bindings.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    scene_bindings.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
    relation_audit = commands.add_parser("scene-relation-audit", help="audit navigation relations on one configured startup line")
    relation_audit.add_argument("--service", choices=WORLD_ENTRIES, default="world")
    preload_audit = commands.add_parser("preload-construction-audit",
                                        help="construct all configured preload scenes and summarize first-refresh outcomes")
    preload_audit.add_argument("--service", choices=WORLD_ENTRIES, default="world")
    preload_audit.add_argument("--seed", type=int, default=0)
    alpha = commands.add_parser("alpha-slots", help="join one bits_alpha.byte with its scene's layer.xml by numeric slot")
    alpha.add_argument("tile", help="scene/(x,z), relative to the scene resource root")
    area_entry = commands.add_parser("area-entry", help="trace regional script entry registrations in the offline tables")
    add_area_entry_arguments(area_entry)
    boot = commands.add_parser("boot", help="load server tables, named refresh data and script source into memory")
    serve = commands.add_parser("serve-scenes", help="answer local JSON-lines queries from resident scene resources")
    serve_selection = serve.add_mutually_exclusive_group(required=True)
    serve_selection.add_argument("--scene-id", type=int, action="append", default=[],
                                 help="scene to initialize; repeat for a batch")
    serve_selection.add_argument("--configured-preload", action="store_true",
                                 help="retain startup scenes selected by the configured service")
    serve.add_argument("--offline-clock", action="store_true",
                       help="accept explicit local clock samples for the configured resident scene snapshot")
    serve.add_argument("--on-demand-resources", action="store_true",
                       help="allow local requests to read and retain individual scene resource sets after startup")
    serve.add_argument("--offline-door-state", action="store_true",
                       help="enable local instance door observations and explicit neighbor-slot changes")
    serve.add_argument("--offline-first-refresh", action="store_true",
                       help="enable selected offline first-refresh object registrations")
    serve.add_argument("--offline-scene-timer", action="store_true",
                       help="schedule a local resource observation using the archived scene delay")
    serve.add_argument("--offline-gameplay", action="store_true",
                       help="enable extracted duoqi flag-scoring and zhenyaota tower runtime transitions")
    serve.add_argument("--offline-event-watch", type=Path, metavar="FILE",
                       help="check a local world event table copy every 1500 offline logic steps")
    serve.add_argument("--from-config", action="store_true", help="select the world root from launcher configuration")
    serve.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
    serve.add_argument("--trace-navigation", action="store_true",
                       help="include navigation attempts and unattempted archive candidates in scene replies")
    serve.add_argument("--refresh-templates", action="store_true",
                       help="include NPC and still definitions in refresh replies")
    serve.add_argument("--synthetic-actors", action="store_true", help="enable temporary, local test actors")
    serve.add_argument("--startup-callback-fixture",
                       help="run one fixed original callback fixture before reporting scene readiness")
    serve.add_argument("--actor-checkpoint", type=Path, help="explicit destination for local synthetic actor checkpoints")
    serve.add_argument("--restore-actors", action="store_true", help="validate a checkpoint and restore its logical records")
    gateway = commands.add_parser("serve-gateway", help="run pure-Python loopback UDP XCLS2 gateway and GMS/World handler")
    gateway.add_argument("--bind", choices=("127.0.0.1",), default="127.0.0.1",
                         help="loopback bind address (restricted to 127.0.0.1)")
    gateway.add_argument("--port", type=int, default=0, help="UDP port to bind (0 for ephemeral port)")
    gateway.add_argument("--save-dir", type=Path, help="optional directory for v11 character save persistence")
    gateway.add_argument("--rust-position-worker", type=Path, help="local Rust world-worker executable for scenes 80 and 133")
    gateway.add_argument("--buzhoushan-practice", action="store_true",
                         help="add three temporary counterattacking sentries in isolated scene 133")
    gateway.add_argument("--training-dummy", action="store_true", help="include a regenerating practice target")
    gateway.add_argument("--training-roster", type=Path, help="enable local practice career selection")
    gateway.add_argument("--rust-position-journal", type=Path, help="separate persistent location journal for the isolated scene 133 run")
    gateway.add_argument("--scene-id", type=int, default=202, help="resident scene ID used for terrain landing/move queries")
    gateway.add_argument("--initialize-scene", action="store_true", help="attach a constructed scene to the UDP gateway")
    gateway.add_argument("--spawn-xz", nargs=2, type=float,
                         help="explicit ground X/Z for the test route (default in the novice preview: playerbegin)")
    gateway.add_argument("--line-port", type=int, help="serve the isolated test account's line entry on this loopback port")
    gateway.add_argument("--preview-world-entry", action="store_true",
                         help="send experimental initial world packets using isolated fixture fields")
    gateway.add_argument("--preview-sight-radius", type=float,
                         help="send nearby character and still-object changes within this horizontal radius")
    gateway.add_argument("--from-config", action="store_true", help="select the world root using launcher configuration")
    gateway.add_argument("--service", choices=WORLD_ENTRIES, help="launcher configuration to use with --from-config")
    gateway.add_argument("--max-seconds", type=float, default=1.0, help="maximum lifetime before clean shutdown")
    gateway.add_argument("--status-file", type=Path, help="publish a live JSON snapshot of the loopback gateway")
    gateway.add_argument("--capture-world-actions", action="store_true",
                         help="include selected post-entry gameplay request bytes in the local status snapshot")
    gateway.add_argument("--self-test", action="store_true", help="run loopback UDP self-test cycle against the live server")
    boot.add_argument("--main-id", type=int, action="append", help="load selected main IDs (default: all server entries)")
    boot.add_argument("--script-startup", action="store_true", help="report static startup script requests and source provenance")
    boot.add_argument("--item-category", type=int, action="append", help="query a static table-41 category after loading")
    boot.add_argument("--scene-areas", type=int, action="append", help="compare original and startup area IDs for a scene")
    boot.add_argument("--area-weather", type=int, action="append", help="query the area and weather inputs for a scene")
    boot.add_argument("--passive-group", type=int, action="append", help="query the startup passive group for a skill ID")
    boot.add_argument("--merchant", type=int, action="append", help="query a merchant's startup product candidates")
    boot.add_argument("--method-group", nargs=2, action="append", default=[], metavar=("GROUP", "ORDINAL"),
                      help="read the static method reference at a group's zero-based ordinal")
    boot.add_argument("--method-id", type=int, action="append", help="query a method by its ID and resolve static child references")
    boot.add_argument("--method-unit", type=int, action="append", help="read a method unit and its static child references")
    boot.add_argument("--pet-workshop", type=int, action="append", help="query a static pet-workshop registration")
    boot.add_argument("--interlocution-year", type=int, help="evaluate holiday index dates in a fixed year")
    boot.add_argument("--dynamic-id", type=int, action="append", help="load selected dynamic IDs")
    boot.add_argument("--scene-id", type=int, action="append", default=[], help="prepare scene data by table 123 ID")
    preload_mode = boot.add_mutually_exclusive_group()
    preload_mode.add_argument("--preload-scenes", action="store_true", help="prepare all scenes with startup type 1 or 33")
    preload_mode.add_argument("--configured-preload", action="store_true",
                              help="load startup scenes routed to the configured host and resolve script requests")
    boot.add_argument("--preload-refresh", type=int, action="append", default=[], metavar="SCENE_ID",
                      help="report scene startup eligibility and refresh resources for this preload candidate")
    boot.add_argument("--navigation", action="store_true", help="preload mode-0 navigation for every selected scene")
    boot.add_argument("--component", action="append", help="scene component or member path (defaults: mark, height)")
    boot.add_argument("--query", nargs=4, action="append", default=[], metavar=("SCENE", "AREA", "KIND", "KEY"),
                      help="after closing the mount, query an NPC or still refresh key; repeat for more queries")
    boot.add_argument("--refresh-templates", action="store_true",
                      help="include NPC and still definitions in --query results")
    boot.add_argument("--point", nargs=3, action="append", default=[], metavar=("SCENE", "ALIAS", "INDEX"),
                      help="read one named scene point by the native zero-based ordinal after mount closure")
    boot.add_argument("--from-config", action="store_true", help="select the world root from the recovery launcher configuration")
    boot.add_argument("--service", choices=WORLD_ENTRIES, help="choose the launcher configuration (requires --from-config)")
    batch = commands.add_parser("verify", help="read and parse all members in selected namespaces")
    batch.add_argument("--namespace", action="append", choices=NAMESPACES)
    batch.add_argument("--catalog", type=Path, help="also verify paths and SHA-256 against frozen TSVs")
    batch.add_argument("--output", type=Path, help="write the full report as UTF-8 JSON")
    args = parser.parse_args()
    if not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    if args.command == "area-entry":
        print(json.dumps(query_area_entry(args.input, args), ensure_ascii=False, indent=2))
        return
    if args.command == "player-inventory":
        from player_save_codec import LIMIT, read_player_items

        try:
            with args.input.open("rb") as stream:
                items = read_player_items(stream.read(LIMIT + 1), frame_bounded=args.frame_bounded)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        rows = [{"item_id": str(item_id), **item} for item_id, item in sorted(items.items())]
        print(json.dumps({"count": len(rows), "items": rows}, ensure_ascii=False, indent=2))
        return
    if args.command == "starter-inventory":
        from configured_world import open_configured_world
        from starter_inventory import CAREER_TABLE, STARTER_TABLES, starter_inventory_plan
        from world_data import TableSet

        mount, _ = open_configured_world(args.input, ("mb",), service="world")
        with mount as resources:
            tables = TableSet.load(resources, "mb", STARTER_TABLES)
            careers = [args.career] if args.career is not None else sorted(tables.manager.table(CAREER_TABLE).by_key)
            plans = [starter_inventory_plan(tables, args.model, career) for career in careers]
        print(json.dumps({"plans": plans}, ensure_ascii=False, indent=2))
        return
    if args.command == "database-schema":
        from database_schema import audit_database_schema

        result = audit_database_schema(args.input, database=args.database, table=args.table)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["tables"]:
            raise SystemExit(1)
        return
    if args.command == "service-resources":
        from service_static_inputs import STATIC_SERVICES, service_static_inputs

        result = service_static_inputs(args.input, dict.fromkeys(args.service) if args.service else STATIC_SERVICES)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "mesh-logic-inventory":
        from configured_world import open_configured_world
        from mesh_logic_inventory import mesh_logic_inventory

        if args.service is not None and not args.from_config:
            parser.error("mesh-logic-inventory --service requires --from-config")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, ("mb", "scn"), service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, "scn"), None
        with mount as resources:
            result = mesh_logic_inventory(resources, configuration)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["meshes"] or result["errors"]:
            raise SystemExit(1)
        return
    if args.command == "scene-input-audit":
        from configured_world import open_configured_world
        from scene_input_audit import audit_scene_inputs

        if args.service is not None and not args.from_config:
            parser.error("scene-input-audit --service requires --from-config")
        namespaces = ("mb", "scn")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, namespaces, service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, namespaces), None
        with mount as resources:
            result = audit_scene_inputs(resources, configuration)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "mark-region-inventory":
        from configured_world import open_configured_world
        from mark_region_inventory import inventory_mark_regions

        if args.service is not None and not args.from_config:
            parser.error("mark-region-inventory --service requires --from-config")
        namespaces = ("mb", "scn")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, namespaces, service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, namespaces), None
        with mount as resources:
            result = inventory_mark_regions(resources, configuration)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["files"] or result["file_states"].get("invalid_mark"):
            raise SystemExit(1)
        return
    if args.command == "script-source-inventory":
        from configured_world import open_configured_world
        from script_source_inventory import script_source_inventory

        if args.service is not None and not args.from_config:
            parser.error("script-source-inventory --service requires --from-config")
        if args.define and not args.entry:
            parser.error("script-source-inventory --define requires --entry")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, "script", service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, "script"), None
        with mount as resources:
            result = script_source_inventory(resources)
        if args.entry:
            from script_include_plan import script_include_plan

            result = script_include_plan(result, args.entry, args.define)
        if configuration is not None:
            result.update(configuration=configuration["entry"], world_root=configuration["world_root_in_payload"])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if (result["state"] != "projected" if args.entry else not result["source_count"] or result["source_errors"]):
            raise SystemExit(1)
        return
    if args.command == "script-vm-audit":
        from configured_world import open_configured_world
        from pixel_script_vm import audit_script_corpus

        if args.service is not None and not args.from_config:
            parser.error("script-vm-audit --service requires --from-config")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, "script", service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, "script"), None
        with mount as resources:
            result = audit_script_corpus(resources)
        if configuration is not None:
            result.update(configuration=configuration["entry"], world_root=configuration["world_root_in_payload"])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "startup-preload":
        from configured_world import open_configured_world
        from preload_refresh import configured_preload_report

        if args.compiled_area_callback_fixture and not (sys.flags.isolated and sys.flags.no_site):
            parser.error("compiled area callback fixtures require Python -I -S")
        include_scripts = (args.script_requests or args.script_dependencies
                           or args.script_dispatch_fixture or args.compiled_area_callback_fixture
                           or args.scene_timer_fixture or args.scene_timer_state_fixture or args.scene_player_entry_fixture)
        namespaces = ("mb", "scn", "script") if include_scripts else ("mb", "scn")
        mount, configuration = open_configured_world(args.input, namespaces, service=args.service)
        result = configured_preload_report(mount, configuration, include_script_requests=include_scripts,
                                           include_scene_timer=args.scene_timer_fixture,
                                           include_scene_timer_state=args.scene_timer_state_fixture,
                                           include_scene_player_entry=args.scene_player_entry_fixture,
                                           include_script_dependencies=args.script_dependencies)
        result["configuration"] = configuration
        if args.script_dispatch_fixture:
            from startup_script_dispatch import startup_dispatch_fixture

            result["script_dispatch_fixture"] = startup_dispatch_fixture(result)
        if args.compiled_area_callback_fixture:
            from startup_script_dispatch import compiled_area_dispatch_fixture

            result["compiled_area_callback_fixture"] = compiled_area_dispatch_fixture(result)
        if args.scene_timer_fixture:
            from startup_scene_timer import scene_timer_fixture

            result["scene_timer_fixture"] = scene_timer_fixture(result)
        if args.scene_timer_state_fixture:
            from scene_timer_state_fixture import scene_timer_state_fixture

            result["scene_timer_state_fixture"] = scene_timer_state_fixture(result)
        if args.scene_player_entry_fixture:
            from scene_player_entry_fixture import scene_player_entry_fixture

            result["scene_player_entry_fixture"] = scene_player_entry_fixture(result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] != "resources_loaded":
            raise SystemExit(1)
        return
    if args.command == "config":
        from configured_world import configuration_summary, load_startup_config
        entry = SERVICE_ENTRIES[args.service]
        result = configuration_summary(load_startup_config(args.input, entry=entry), entry=entry)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "scene-relation-audit":
        from configured_world import open_configured_world
        from scene_navigation_bindings import audit_configured_relations

        mount, configuration = open_configured_world(args.input, ("mb", "scn"), service=args.service)
        with mount as resources:
            result = audit_configured_relations(resources, configuration)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return
    if args.command == "preload-construction-audit":
        from collections import Counter
        from area_query import REFRESH_TEMPLATE_TABLES
        from configured_world import open_configured_world
        from preload_refresh import configured_host_type
        from scene_construction import construct_scene
        from still_door_init import DOOR_TEMPLATE_TABLES
        from world_snapshot import WorldSnapshot

        mount, configuration = open_configured_world(args.input, ("mb", "dynamicmb", "script", "scn"),
                                                     service=args.service)
        host = configured_host_type(configuration)
        main_ids = tuple(dict.fromkeys((*REFRESH_TEMPLATE_TABLES, *DOOR_TEMPLATE_TABLES)))
        with mount as resources:
            snapshot = WorldSnapshot.load(resources, navigation=True, main_ids=main_ids, dynamic_ids=(),
                                          preload_host=host, retain_configured_scenes=True,
                                          character_encoding=configuration["character_encoding"])
        scenes_summary = []
        total_non_init = Counter()
        for instance_id, (candidate, scene) in enumerate(snapshot.configured_scenes, 1):
            receipt, objects = construct_scene(snapshot.data, scene, candidate, instance_id, args.seed)
            npc_rows = still_rows = 0
            non_init = Counter()
            for area in receipt["areas"]:
                for route in area.get("first_refresh", {}).get("routes", ()):
                    rows = route.get("rows", ())
                    if route["kind"] == "npc":
                        npc_rows += len(rows)
                    else:
                        still_rows += len(rows)
                    for row in rows:
                        for attempt in row.get("attempts", ()):
                            if attempt["state"] != "initialized":
                                key = f"{route['kind']}:{attempt['state']}:{attempt.get('navigation_status', '')}"
                                non_init[key] += 1
                                total_non_init[key] += 1
            scenes_summary.append({
                "scene_id": candidate["scene_id"],
                "directory": scene.entry.directory,
                "area_count": len(receipt["area_list_ids"]),
                "npc_rows": npc_rows,
                "still_rows": still_rows,
                "registered_objects": len(objects.objects),
                "non_initialized_counts": dict(sorted(non_init.items())),
            })
        result = {
            "scope": "offline_preload_construction_audit",
            "service": args.service,
            "seed": args.seed,
            "scene_count": len(scenes_summary),
            "total_areas": sum(item["area_count"] for item in scenes_summary),
            "total_npc_rows": sum(item["npc_rows"] for item in scenes_summary),
            "total_still_rows": sum(item["still_rows"] for item in scenes_summary),
            "total_registered_objects": sum(item["registered_objects"] for item in scenes_summary),
            "non_initialized_summary": dict(sorted(total_non_init.items())),
            "scenes": scenes_summary,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return
    if args.command in ("scene-resource-report", "scene-relation-bindings"):
        from configured_world import open_configured_world
        from scene_catalog import SceneCatalog
        from scene_resource_report import describe_scene

        if args.service is not None and not args.from_config:
            parser.error(f"{args.command} --service requires --from-config")
        namespaces = ("mb", "scn")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, namespaces, service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, namespaces), None
        with mount as resources:
            catalog = SceneCatalog(resources)
            if args.command == "scene-relation-bindings":
                from scene_navigation_bindings import inspect_bindings

                result = inspect_bindings(catalog, args.scene_id)
            else:
                mesh_faces = [(mesh_id, int(face_index)) for mesh_id, face_index in args.mesh_face]
                result = describe_scene(catalog, args.scene_id, heights=args.height_cell, height_points=args.height_at,
                                        rectangles=args.rect_node, mesh_faces=mesh_faces,
                                        edges=args.relation, markers=args.mark_node, bind_relations=args.bind_relations)
        if configuration is not None:
            result["configuration"] = configuration["entry"]
            result["world_root"] = configuration["world_root_in_payload"]
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return
    if args.command == "scene":
        from dataclasses import asdict
        from scene_catalog import SceneCatalog

        if args.preload_candidates and (args.height_at is not None or args.at_mark is not None
                                        or args.navigation or args.mesh_doors is not None):
            parser.error("scene detail queries require --id")
        namespaces = ("mb",) if args.preload_candidates else ("mb", "scn")
        with WorldResources(args.input, namespaces=namespaces) as resources:
            catalog = SceneCatalog(resources)
            if args.preload_candidates:
                result = [asdict(entry) for entry in catalog.preload_candidates()]
            elif args.navigation:
                result = catalog.load_navigation(args.id).summary()
            elif args.mesh_doors is not None:
                from scene_resources import dnm_door_records, dnm_member

                entry = catalog.lookup(args.id)
                path = dnm_member(args.mesh_doors)
                mesh = catalog.load_component(args.id, path)
                prefixes = ()
                if catalog.component_status(args.id, "sitelist") == "available":
                    sites = catalog.load_component(args.id, "sitelist")
                    prefixes = sites["door_prefixes"].get(args.mesh_doors, ())
                result = {"scope": "offline_dnm_door_records", "scene_id": args.id, "mesh_id": args.mesh_doors,
                          "source": dict(catalog.sources["scn", f"{entry.directory}/{path}"]),
                          "doors": dnm_door_records(mesh, prefixes)}
            elif args.height_at is not None or args.at_mark is not None:
                result = query_scene_height(catalog, args.id, args.height_at, args.at_mark)
            else:
                scene_data = catalog.load(args.id)
                result = {"entry": asdict(scene_data.entry), "mark_root": scene_data.mark.tag,
                          "terrain_tiles": len(scene_data.terrain.tiles)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "alpha-slots":
        from pathlib import PurePosixPath
        from resource_mount import describe_member
        from scene_resources import load_scene_resource, terrain_alpha_slots

        tile = PurePosixPath(args.tile)
        if tile.is_absolute() or len(tile.parts) != 2 or ".." in tile.parts:
            parser.error("alpha-slots requires a scene-relative tile such as fb_100ren/(2,2)")
        with WorldResources(args.input, ("scn",)) as resources:
            mask_file = resources.read("scn", str(tile / "bits_alpha.byte"))
            layer_file = resources.read("scn", str(tile.parent / "layer.xml"))
        mask = load_scene_resource(mask_file.path, mask_file.data)
        layer_xml = load_scene_resource(layer_file.path, layer_file.data)
        slots = [{"index": slot["index"], "descriptor": slot["descriptor"],
                  "samples": len(slot["samples"]), "sha256": hashlib.sha256(slot["samples"]).hexdigest()}
                 for slot in terrain_alpha_slots(mask, layer_xml)]
        result = {"scope": "offline_numeric_layer_association", "tile": str(tile), "mask": mask["mask"],
                  "inputs": {str(item.path): describe_member(item) for item in (mask_file, layer_file)}, "slots": slots}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "boot":
        boot_world(args, parser)
        return
    if args.command == "serve-scenes":
        from resident_scene_service import callback_fixture_cases, run

        if args.service is not None and not args.from_config:
            parser.error("serve-scenes --service requires --from-config")
        if args.configured_preload and not args.from_config:
            parser.error("serve-scenes --configured-preload requires --from-config")
        if args.offline_clock and not args.configured_preload:
            parser.error("serve-scenes --offline-clock requires --configured-preload")
        if args.offline_door_state and not args.configured_preload:
            parser.error("serve-scenes --offline-door-state requires --configured-preload")
        if args.offline_first_refresh and not args.configured_preload:
            parser.error("serve-scenes --offline-first-refresh requires --configured-preload")
        if args.on_demand_resources and not args.configured_preload:
            parser.error("serve-scenes --on-demand-resources requires --configured-preload")
        if args.offline_scene_timer and not args.offline_clock:
            parser.error("serve-scenes --offline-scene-timer requires --offline-clock")
        if args.offline_gameplay and not args.configured_preload:
            parser.error("serve-scenes --offline-gameplay requires --configured-preload")
        if args.offline_event_watch is not None and not args.offline_clock:
            parser.error("serve-scenes --offline-event-watch requires --offline-clock")
        if args.actor_checkpoint is not None and not args.synthetic_actors:
            parser.error("serve-scenes --actor-checkpoint requires --synthetic-actors")
        if args.restore_actors and args.actor_checkpoint is None:
            parser.error("serve-scenes --restore-actors requires --actor-checkpoint")
        if args.startup_callback_fixture is not None:
            if args.startup_callback_fixture not in callback_fixture_cases():
                parser.error("unknown startup callback fixture case")
            if not (sys.flags.isolated and sys.flags.no_site):
                parser.error("startup callback fixtures require Python -I -S")
        sys.stdin.reconfigure(encoding="utf-8")
        raise SystemExit(run(args.input, args.scene_id, sys.stdin, sys.stdout,
                             from_config=args.from_config, service=args.service or "world",
                             synthetic_actors=args.synthetic_actors, checkpoint_path=args.actor_checkpoint,
                             restore_actors=args.restore_actors,
                             startup_callback_fixture=args.startup_callback_fixture,
                             trace_navigation=args.trace_navigation, refresh_templates=args.refresh_templates,
                             configured_preload=args.configured_preload, offline_clock=args.offline_clock,
                             offline_scene_timer=args.offline_scene_timer, offline_event_watch=args.offline_event_watch,
                             on_demand_resources=args.on_demand_resources, offline_door_state=args.offline_door_state,
                             offline_first_refresh=args.offline_first_refresh,
                             offline_gameplay=args.offline_gameplay))
    if args.command == "serve-gateway":
        from rust_position_worker import RustPositionWorker
        if args.capture_world_actions and (args.status_file is None or args.self_test):
            parser.error("world action capture requires a manual loopback run with a status file")
        if bool(args.rust_position_worker) != bool(args.rust_position_journal):
            parser.error("pass both Rust position worker and journal paths")
        if args.buzhoushan_practice and (args.scene_id != 133 or not args.rust_position_worker
                                         or args.bind != "127.0.0.1"):
            parser.error("practice requires the scene 133 loopback Rust gateway")
        if args.training_dummy and not args.buzhoushan_practice:
            parser.error("training dummy requires --buzhoushan-practice")
        if args.training_roster and not (args.training_dummy and args.status_file):
            parser.error("career selection requires a training session with a status file")
        if args.rust_position_worker and not (
            args.scene_id in (80, 133) and args.initialize_scene and args.preview_world_entry
            and args.line_port is not None and not args.self_test and args.save_dir is not None
            and args.from_config and args.service == "world"
        ):
            parser.error("Rust position authority requires configured scene 80 or 133 preview, line entry and isolated saves")
        from contextlib import ExitStack
        import time
        from configured_world import open_configured_world
        from gateway_line import LineObservations, listen_for_line, read_test_ticket
        from native_gateway_server import NativeGatewayClient, NativeGatewayServer
        from gateway_scene import (
            EMOTE_TABLE, IDLE_MOVEMENT_TABLE, SOCIAL_SKILL_TABLES, GatewayScene, configured_idle_actions,
            configured_social_actions,
        )
        from gateway_scene_script import PLAYER_DWORD_FLAG_TABLE, QUEST_TABLE, bind_novice_scene_script
        from gateway_world_entry import PLAYER_ATTRIBUTE_TABLE
        from preload_refresh import configured_host_type
        from resident_scene_service import _height
        from scene_construction import construct_scene
        from scene_areas import SCENE_TABLE
        from text_resources import DEFAULT_CHARACTER_ENCODING
        from world_snapshot import WorldSnapshot
        from area_query import REFRESH_TEMPLATE_TABLES, build_mark_aliases
        from scene_refresh_objects import NPC_COMBAT_ATTRIBUTES_TABLE
        from starter_inventory import STARTER_TABLES
        from item_use_runtime import ITEM_USE_TABLES, ItemUseRuntime
        from trial_combat import TrialCombat, TRIAL_COMBAT_TABLES
        from field_combat import FIELD_TABLES, place_practice_sentries

        if args.service is not None and not args.from_config:
            parser.error("serve-gateway --service requires --from-config")
        field_enabled = (args.scene_id == 80 or args.buzhoushan_practice) and args.rust_position_worker is not None
        starter_enabled = (args.initialize_scene and args.preview_world_entry
                           and args.line_port is not None and (args.service or "world") == "world"
                           and (args.scene_id == 133 or field_enabled))
        use_novice_marker = starter_enabled and args.spawn_xz is None
        if args.initialize_scene and not args.from_config:
            parser.error("initialized gateway requires --from-config")
        if args.initialize_scene and args.self_test and args.spawn_xz is None and not use_novice_marker:
            parser.error("initialized gateway self-test requires --spawn-xz or the novice preview")
        if args.line_port is not None and (not args.initialize_scene or
                                          (args.spawn_xz is None and not use_novice_marker)):
            parser.error("loopback line entry requires --initialize-scene and --spawn-xz or the novice preview")
        if args.preview_world_entry and not args.initialize_scene:
            parser.error("world entry preview requires --initialize-scene")
        namespaces = ("mb", "dynamicmb", "script", "scn")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, namespaces, service=args.service or "world")
            encoding = configuration["character_encoding"]
        else:
            mount, encoding = WorldResources(args.input, namespaces), DEFAULT_CHARACTER_ENCODING
        world_scene = None
        gzs_index = 1
        x, z = args.spawn_xz or (64.0, 64.0)
        spawn = (x, 0.0, z)
        with mount as resources:
            snap = WorldSnapshot.load(
                resources,
                scene_ids=[] if args.initialize_scene else [args.scene_id],
                components=("height",),
                main_ids=(SCENE_TABLE, PLAYER_ATTRIBUTE_TABLE, PLAYER_DWORD_FLAG_TABLE, QUEST_TABLE, 121, 149, 503, 504,
                          *REFRESH_TEMPLATE_TABLES, NPC_COMBAT_ATTRIBUTES_TABLE,
                          *((EMOTE_TABLE, IDLE_MOVEMENT_TABLE, *SOCIAL_SKILL_TABLES,
                             *STARTER_TABLES, *ITEM_USE_TABLES, *TRIAL_COMBAT_TABLES)
                            if starter_enabled else ()), *(FIELD_TABLES if field_enabled else ()))
                if args.initialize_scene else (SCENE_TABLE,),
                dynamic_ids=(),
                character_encoding=encoding,
            )
            if args.initialize_scene:
                host = configured_host_type(configuration)
                gzs_index = host["server_index"]
                if host["status"] != "known" or gzs_index is None:
                    parser.error("configured gateway line could not be resolved")
                definition = snap.scene_definition(args.scene_id, host)
                if definition["native_route"] != "eligible_for_construction":
                    parser.error("scene is not eligible on the configured line")
                load, scene = snap.read_scene_resource_set(resources, definition)
                if scene is None:
                    parser.error(f"scene construction resources unavailable: {load['status']}")
                receipt, objects = construct_scene(snap.data, scene, definition, 1, 0)
                if args.buzhoushan_practice:
                    place_practice_sentries(scene, objects, snap.data.main.manager, training=args.training_dummy)
                attributes = snap.data.main.manager.tables.get(PLAYER_ATTRIBUTE_TABLE)
                client_attribute_ids = (
                    key for key, row in attributes.by_key.items()
                    if key not in attributes.ambiguous and len(row.cells) > 2
                    and int(row.cells[2].strip() or "0")
                ) if attributes is not None else ()
                world_scene = GatewayScene(scene, receipt, objects, gzs_index,
                                           client_attribute_ids=client_attribute_ids,
                                           entry_script=bind_novice_scene_script(snap.data, receipt, objects)
                                           if args.preview_world_entry else None,
                                           starter_tables=snap.data.main if starter_enabled else None,
                                           item_use=ItemUseRuntime(snap.data, receipt["instance_id"])
                                           if starter_enabled else None,
                                           trial_combat=TrialCombat(snap.data.main.manager, objects.objects)
                                           if starter_enabled else None,
                                           idle_actions=configured_idle_actions(snap.data.main.manager)
                                           if starter_enabled else None,
                                           social_actions=configured_social_actions(snap.data.main.manager)
                                           if starter_enabled else None)
                if use_novice_marker:
                    markers = build_mark_aliases(scene.components["mark"], f"{scene.entry.directory}/mark.xml")
                    playerbegin = markers.get("playerbegin", ())
                    if len(playerbegin) != 1 or playerbegin[0]["position"] is None:
                        parser.error("novice scene requires one valid playerbegin marker for the test route")
                    try:
                        spawn = tuple(world_scene.resolve_entry(playerbegin[0]["position"])["xyz"])
                    except ValueError as exc:
                        parser.error(f"novice scene playerbegin cannot be placed: {exc}")
                snap.scenes[args.scene_id] = scene

        def terrain_lookup(scene_id, x, z):
            scene = snap.scenes.get(scene_id)
            if scene is None or scene.components.get("height") is None:
                return 0.0
            return float(_height(scene, x, z)["height"])

        line = ExitStack()
        line_observations = None
        try:
            position_worker = (line.enter_context(RustPositionWorker(
                args.rust_position_worker, args.rust_position_journal,
                radius=math.ceil(args.preview_sight_radius or 16))) if args.rust_position_worker else None)
            if position_worker is not None:
                world_scene.item_use.prepare_experience_item = position_worker.prepare_experience_item
                world_scene.trial_combat.ground_cast = position_worker.ground_cast
                world_scene.trial_combat.physical_noncritical = position_worker.physical_noncritical
                world_scene.trial_combat.spell_noncritical = position_worker.spell_noncritical
                world_scene.trial_combat.cast_method_jump = position_worker.cast_method_jump
            srv = NativeGatewayServer(
                host=args.bind,
                port=args.port,
                save_dir=args.save_dir,
                terrain_lookup=terrain_lookup,
                default_scene_id=args.scene_id,
                default_gzs_index=gzs_index,
                world_scene=world_scene,
                use_1024bit_client_port=args.line_port is not None,
                client_lobby=args.line_port is not None,
                preview_world_entry=args.preview_world_entry,
                preview_sight_radius=args.preview_sight_radius,
                position_worker=position_worker,
                capture_world_actions=args.capture_world_actions,
            ).start()
        except BaseException:
            line.close()
            raise
        try:
            report = {
                "scope": "loopback_native_gateway",
                "bind": srv.address[0],
                "port": srv.port,
                "scene_id": args.scene_id,
                "terrain_loaded": args.scene_id in snap.scenes and snap.scenes[args.scene_id].components.get("height") is not None,
            }
            line_address = None
            if args.self_test or args.line_port is not None:
                def allocate_fixture_route():
                    return srv.provision_route(account="gwbot1", account_id=7001, character_id=90001,
                                               character_name="网关测试甲", default_xyz=spawn,
                                               route_password=0 if args.line_port is not None else None)

                if args.line_port is not None:
                    line_observations = LineObservations()
                    line_address = line.enter_context(listen_for_line(
                        srv.address, allocate_fixture_route, args.line_port, observations=line_observations,
                    ))
                    report["line_entry"] = {"bind": line_address[0], "port": line_address[1]}
            if args.self_test:
                x, y, z = spawn
                xyz_b = [x + 1, y, z + 1] if world_scene is not None else [70.0, 0.0, 70.0]
                t_b = srv.provision_route(account="gwbot2", account_id=7002, character_id=90002, character_name="网关测试乙", default_xyz=xyz_b)
                if line_address is not None:
                    ticket = read_test_ticket(line_address)
                    t_a = srv.directory_by_client_id[ticket["client_id"]]
                    report["line_entry"]["ticket_matches_gateway"] = (
                        ticket["address"] == srv.address and ticket["token"] == t_a["route_password"])
                else:
                    t_a = allocate_fixture_route()
                    ticket = {"address": srv.address, "client_id": t_a["client_id"], "token": t_a["route_password"]}
                with NativeGatewayClient(ticket["address"]) as ca, NativeGatewayClient(srv.address) as cb:
                    sight_previous = {}
                    sight_frames = {}

                    def collect_sight(stage, *, include_a=True):
                        current = srv.snapshot()["preview_sight"]
                        sight_frames[stage] = {}
                        for client, character_id in ((ca, t_a["character_id"]), (cb, t_b["character_id"])):
                            if not include_a and client is ca:
                                continue
                            before = sight_previous.get(character_id, {})
                            after = current[character_id]
                            count = len(before.keys() - after.keys())
                            count += sum(1 if after[key] == "still" else 2 for key in after.keys() - before.keys())
                            sight_frames[stage][character_id] = [client.recv_channel(0).hex() for _ in range(count)]
                        sight_previous.clear()
                        sight_previous.update(current)

                    ca.handshake(ticket["client_id"], ticket["token"])
                    cb.handshake(t_b["client_id"], t_b["route_password"])
                    noop_rep = ca.send_noop(stage=0)
                    ca.gms_login("gwbot1", "pw")
                    cb.gms_login("gwbot2", "pw")
                    lobby = ca.gms_query_lobby() if line_address is not None else None
                    selected_a = ca.gms_select_character(t_a["character_id"])
                    cb.gms_select_character(t_b["character_id"])
                    enter_a = ca.gms_enter_world()
                    cb.gms_enter_world()
                    first_world_packets = [ca.recv_channel(0).hex() for _ in range(4)] if args.preview_world_entry else None
                    entered = srv.snapshot().get("world")
                    if args.preview_sight_radius is not None:
                        for _ in range(4):
                            cb.recv_channel(0)
                        collect_sight("entered")
                        cb.world_move(x + 24, 0.0, z + 1, (1 << 63) | 1)
                        collect_sight("apart")
                        cb.world_move(x + 1, 0.0, z + 1, (1 << 63) | 1)
                        collect_sight("returned")
                    ca.world_move(x + 4, 0.0, z + 4, (1 << 63) | 1)
                    ca.world_stop()
                    if args.preview_sight_radius is not None:
                        collect_sight("moved")
                    cb.send_private_chat("网关测试甲", "loopback-ok")
                    chat = ca.recv_private_chat()
                    moved = srv.snapshot().get("world")
                    end_a = ca.world_return_to_selection()
                    if args.preview_sight_radius is not None:
                        collect_sight("departed", include_a=False)
                    report["self_test"] = {
                        "passed": bool(enter_a["success"] and end_a["success"] and noop_rep.stage == 1 and chat["text"] == "loopback-ok"),
                        "noop_stage": noop_rep.stage,
                        "chat_sender": chat["sender"],
                        "chat_text": chat["text"],
                    }
                    if world_scene is not None:
                        report["self_test"].update(entered=entered, moved=moved, after_leave=srv.snapshot()["world"])
                    if lobby is not None:
                        report["self_test"].update(lobby=lobby, selected=selected_a)
                    if first_world_packets is not None:
                        report["self_test"]["first_world_packets"] = first_world_packets
                    if args.preview_sight_radius is not None:
                        report["self_test"]["sight_frames"] = sight_frames
            elif args.status_file is not None:
                status_path = args.status_file
                roster = None
                if args.training_roster:
                    from training_roster import TrainingRoster
                    roster = TrainingRoster(args.training_roster, status_path, world_scene, args.save_dir)
                staging_path = status_path.with_name(status_path.name + ".tmp")
                deadline = time.monotonic() + max(0.05, args.max_seconds)
                while True:
                    if roster:
                        report["training"] = roster.poll(srv)
                    snapshot = srv.snapshot()
                    if line_observations is not None:
                        report["line_entry"]["observations"] = line_observations.snapshot()
                    staging_path.write_text(json.dumps({**report, "gateway_snapshot": snapshot},
                                                       ensure_ascii=False, indent=2), encoding="utf-8")
                    try:
                        staging_path.replace(status_path)
                    except PermissionError:
                        # A Windows reader can hold the snapshot open across a refresh.
                        if not status_path.is_file():
                            raise
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(0.25, remaining))
            else:
                time.sleep(max(0.05, args.max_seconds))
            report["gateway_snapshot"] = srv.snapshot()
        finally:
            try:
                srv.stop()
            finally:
                line.close()
        if line_observations is not None:
            report["line_entry"]["observations"] = line_observations.snapshot()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if args.self_test and not report["self_test"]["passed"]:
            raise SystemExit(1)
        return
    if args.command == "world-event-reload":
        from configured_world import open_configured_world
        from world_event_reload import WorldEventReload

        if args.service is not None and not args.from_config:
            parser.error("world-event-reload --service requires --from-config")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, ("dynamicmb",), service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, ("dynamicmb",)), None
        with mount as resources:
            event_table = WorldEventReload(resources)
        result = {"scope": "offline_world_event_reload", "table_id": 3,
                  "baseline": event_table.describe(args.event_id),
                  "checks": [event_table.check(path, args.event_id) for path in args.candidate]}
        if configuration is not None:
            result["configuration"] = configuration["entry"]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "world-event-schedule":
        from world_data import TableSet
        from world_event_schedule import EVENT_TABLE, world_event_schedule_report

        if args.service is not None and not args.from_config:
            parser.error("world-event-schedule --service requires --from-config")
        if args.at is not None and args.at.tzinfo is not None:
            parser.error("world-event-schedule --at requires a local date and time without a time zone")
        namespaces = ("dynamicmb",)
        if args.from_config:
            from configured_world import open_configured_world

            mount, configuration = open_configured_world(args.input, namespaces, service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, namespaces), None
        with mount as resources:
            dynamic = TableSet.load(resources, "dynamicmb", (EVENT_TABLE,))
        result = world_event_schedule_report(dynamic, args.event_id, at=args.at)
        if configuration is not None:
            result["configuration"] = configuration["entry"]
            result["world_root"] = configuration["world_root_in_payload"]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] != "loaded":
            raise SystemExit(1)
        return
    if args.command == "world-event-notice-index":
        from configured_world import open_configured_world
        from world_data import TableSet
        from world_event_notices import AREA_TABLE, CLIENT_TEXT_TABLE, EVENT_TABLE, world_event_notice_index

        if args.service is not None and not args.from_config:
            parser.error("world-event-notice-index --service requires --from-config")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, ("dynamicmb", "mb"), service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, ("dynamicmb", "mb")), None
        with mount as resources:
            events = TableSet.load(resources, "dynamicmb", (EVENT_TABLE,)).manager.tables.get(EVENT_TABLE)
            areas = TableSet.load(resources, "mb", (AREA_TABLE,)).manager.tables.get(AREA_TABLE)
        client_tables = None
        if args.client_root is not None:
            if not args.client_root.is_dir():
                parser.error("--client-root must be the local client directory containing mb.dpk or mb/")
            with WorldResources(args.client_root, "mb") as resources:
                client_tables = TableSet.load(resources, "mb", (CLIENT_TEXT_TABLE,))
        result = world_event_notice_index(events, args.event_id, areas=areas, client_tables=client_tables)
        if configuration is not None:
            result.update(configuration=configuration["entry"], world_root=configuration["world_root_in_payload"])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] != "loaded" or result.get("client_text", {}).get("status", "loaded") != "loaded":
            raise SystemExit(1)
        return
    if args.command in ("world-event-scripts", "world-event-state", "world-event-end-index", "world-event-phase-index"):
        from configured_world import open_configured_world
        from world_data import WorldData
        from world_event_scripts import ACTIVITY_TABLE, EVENT_TABLE, REGISTRATION_TABLE, world_event_script_report

        combined = args.command == "world-event-state"
        ordered = args.command in ("world-event-end-index", "world-event-phase-index")
        if args.service is not None and not args.from_config:
            parser.error(f"{args.command} --service requires --from-config")
        if combined and args.at.tzinfo is not None:
            parser.error("world-event-state --at requires a local date and time without a time zone")
        namespaces = ("mb", "dynamicmb", "script")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, namespaces, service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, namespaces), None
        main_ids = ((REGISTRATION_TABLE, ACTIVITY_TABLE)
                    if combined or (not ordered and args.phase == "join") else (REGISTRATION_TABLE,))
        with mount as resources:
            world = WorldData.load(resources, main_ids, (EVENT_TABLE,))
        if combined:
            from world_event_state import world_event_state_report

            result = world_event_state_report(world, args.event_id, at=args.at)
        elif ordered:
            from world_event_scripts import world_event_end_index, world_event_phase_index

            index = world_event_end_index if args.command == "world-event-end-index" else world_event_phase_index
            result = index(world, args.event_id)
        else:
            result = world_event_script_report(world, args.event_id, phase=args.phase)
        if configuration is not None:
            result["configuration"] = configuration["entry"]
            result["world_root"] = configuration["world_root_in_payload"]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] != "loaded":
            raise SystemExit(1)
        return
    if args.command == "travel-resource-index":
        from configured_world import open_configured_world
        from travel_resource_index import TRAVEL_TABLES, travel_resource_index
        from world_data import TableSet

        if args.service is not None and not args.from_config:
            parser.error("travel-resource-index --service requires --from-config")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, ("mb", "scn"), service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, ("mb", "scn")), None
        with mount as resources:
            result = travel_resource_index(TableSet.load(resources, "mb", TRAVEL_TABLES), resources)
        if configuration is not None:
            result.update(configuration=configuration["entry"], world_root=configuration["world_root_in_payload"])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] != "loaded":
            raise SystemExit(1)
        return
    if args.command == "refresh-template-audit":
        from configured_world import open_configured_world
        from refresh_template_audit import audit_refresh_templates

        if args.service is not None and not args.from_config:
            parser.error("refresh-template-audit --service requires --from-config")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, ("mb",), service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, ("mb",)), None
        with mount as resources:
            result = audit_refresh_templates(resources)
        if configuration is not None:
            result["configuration"] = configuration["entry"]
            result["world_root"] = configuration["world_root_in_payload"]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if result["status"] != "loaded":
            raise SystemExit(1)
        return
    if args.command == "table-export":
        from configured_world import open_configured_world
        from table_export import export_tables

        if args.service is not None and not args.from_config:
            parser.error("table-export --service requires --from-config")
        selected = tuple(dict.fromkeys(args.namespace or ("mb", "dynamicmb")))
        if args.table_id and len(selected) != 1:
            parser.error("table-export --table-id requires one --namespace")
        if args.from_config:
            mount, configuration = open_configured_world(args.input, selected, service=args.service or "world")
        else:
            mount, configuration = WorldResources(args.input, selected), None
        archive_sha256 = None
        if args.input.is_file():
            with args.input.open("rb") as stream:
                archive_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
        print(json.dumps({"record": "export", "schema_version": 1, "configuration": configuration,
                          "archive_sha256": archive_sha256},
                         ensure_ascii=False, allow_nan=False))
        failed = False
        with mount as resources:
            for namespace in selected:
                for entry in export_tables(resources, namespace, args.table_id):
                    print(json.dumps(entry, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
                    failed |= entry["record"] == "namespace_error" or entry.get("status") in ("load_error", "unregistered")
        if failed:
            raise SystemExit(1)
        return
    if args.command == "table-info":
        from world_data import TableSet

        if args.service is not None and not args.from_config:
            parser.error("table-info --service requires --from-config")
        if args.from_config:
            from configured_world import open_configured_world
            mount, configuration = open_configured_world(args.input, (args.namespace,), service=args.service or "world")
        else:
            mount = WorldResources(args.input, (args.namespace,))
            configuration = None
        with mount as resources:
            tables = TableSet.load(resources, args.namespace, args.table_ids)
        result = {"namespace": args.namespace, "tables": [tables.table_info(key) for key in args.table_ids]}
        if configuration is not None:
            result["configuration"] = configuration["entry"]
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "table":
        from world_data import TableSet
        with WorldResources(args.input, (args.namespace,)) as resources:
            tables = TableSet.load(resources, args.namespace, [args.table_id])
        if tables.errors or tables.skipped:
            raise ValueError(f"table {args.table_id}: {tables.errors or tables.skipped}")
        manager = tables.manager
        table_data = manager.table(args.table_id)
        result = {"table_id": args.table_id, "key": args.key, "column": args.column,
                  "raw": manager.raw(args.table_id, args.key, args.column),
                  "value": manager.value(args.table_id, args.key, args.column),
                  "row_source": table_data.row(args.key).path, "members": table_data.members}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if args.command == "verify":
        namespaces = tuple(dict.fromkeys(args.namespace or NAMESPACES))
    else:
        namespaces = (args.namespace,)
    with WorldResources(args.input, namespaces=namespaces) as resources:
        if args.command == "list":
            for path in sorted(resources.names(args.namespace)):
                if path.startswith(args.prefix):
                    print(path)
            return
        if args.command == "inspect":
            member = resources.read(args.namespace, args.path)
            result = {"namespace": args.namespace, "path": args.path, "source": member.source,
                      "size": len(member.data), "sha256": hashlib.sha256(member.data).hexdigest(),
                      "result": parse_resource(args.namespace, args.path, member.data)}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return
        reference = expected_members(args.catalog) if args.catalog else None
        result = verify(resources, namespaces, reference)
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for namespace, record in result.items():
            print(namespace, record["listed"], record["parse_status"], "issues", len(record["issues"]))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    if any(record["issues"] for record in result.values()):
        raise SystemExit(1)


def query_scene_height(catalog, scene_id, coords, mark_request):
    from dataclasses import asdict
    from area_query import build_mark_aliases, marker_at_ordinal

    entry = catalog.lookup(scene_id)
    result = {"scope": "offline_terrain_height", "entry": asdict(entry)}
    if mark_request is not None:
        alias, raw_index = mark_request
        index = int(raw_index)
        mark = catalog.load_component(scene_id, "mark")
        group = build_mark_aliases(mark, f"{entry.directory}/mark.xml").get(alias, ())
        point = marker_at_ordinal(group, index)
        if point is None:
            raise LookupError(f"scene {scene_id}: marker {alias!r} ordinal {index} outside group of {len(group)}")
        if point["position"] is None:
            raise ValueError(f"scene {scene_id}: marker {alias!r} ordinal {index} has invalid coordinates")
        x, _, z = point["position"]
        result.update(alias=alias, index=index, count=len(group), point=point)
    else:
        x, z = coords

    if not (math.isfinite(x) and math.isfinite(z)):
        raise ValueError("terrain coordinates must be finite")
    terrain = catalog.load_component(scene_id, "height")
    if x.is_integer() and z.is_integer():
        height, method = terrain.sample(int(x), int(z)), "integer_sample"
    else:
        height, method = terrain.height(x, z), "bilinear"
    result.update(x=x, z=z, height=height, method=method,
                  sources={path: description for (_, path), description in catalog.sources.items()})
    return result


def run_cli():
    try:
        main()
    except RESOURCE_ERRORS as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    run_cli()
