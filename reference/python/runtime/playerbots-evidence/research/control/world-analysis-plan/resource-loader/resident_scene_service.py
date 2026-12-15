"""Run a read-only resource snapshot behind a local JSON-lines pipe."""

import json
from heapq import heappop, heappush
from itertools import count
import sys
from dataclasses import asdict
from datetime import datetime
from pathlib import Path, PurePosixPath
from tarfile import TarError
from uuid import uuid4

from configured_world import open_configured_world
from pixel_script_vm import PixelScriptError
from read_table import resource_path
from resource_mount import WorldResources
from scene_catalog import COMPONENT_PATHS
from scene_door_state import SceneDoorState
from scene_refresh_objects import SceneRefreshObjects
from still_door_init import DOOR_TEMPLATE_TABLES, initial_still_door_request
from synthetic_actor_checkpoint import CheckpointError, SavedActor, SavedPlacement
from synthetic_actor_checkpoint import read_checkpoint_with_receipt, verify_checkpoint, write_checkpoint
from world_snapshot import WorldSnapshot
from area_query import REFRESH_TEMPLATE_TABLES

LIFECYCLE = Path(__file__).resolve().parent.parent / "synthetic-lifecycle"
CALLBACK_FIXTURE = LIFECYCLE.with_name("compiled-zero-arg-callback")
if Path(__file__).is_file():
    for folder in (LIFECYCLE, CALLBACK_FIXTURE):
        if folder.is_dir():
            sys.path.insert(0, str(folder))
from lifecycle_fixture import Handle, LifecycleError, Placement, SceneInstance, SyntheticLifecycle


def _field(request, name, allowed):
    value = request.get(name)
    if type(value) not in allowed:
        raise ValueError(f"invalid or missing request field: {name}")
    return value


def _height(scene, x, z):
    terrain = scene.components.get("height")
    if terrain is None:
        raise LookupError(f"{scene.entry.directory}/{COMPONENT_PATHS['height']}: not loaded")
    # Validate bounds before conversion, including integers outside float range.
    if not (0 <= x < 4096 and 0 <= z < 4096):
        raise ValueError("terrain coordinates must be within the scene")
    x, z = float(x), float(z)
    sample = x.is_integer() and z.is_integer()
    height = terrain.sample(int(x), int(z)) if sample else terrain.height(x, z)
    return {"scene_id": scene.entry.scene_id, "x": x, "z": z, "height": height,
            "method": "integer_sample" if sample else "bilinear"}


def _query(snapshot, request, operation, *, refresh_templates=False):
    if operation not in ("scene", "areas", "marker", "refresh", "refresh-first-dispatch", "npc-free-point", "height",
                         "mesh-adjacency", "mesh-doors", "mesh-logic", "navigation-relations", "travel-line",
                         "mark-regions", "mark-region-at"):
        raise ValueError(f"unsupported operation: {operation}")
    scene_id = _field(request, "scene_id", (int,))
    if scene_id not in snapshot.scenes:
        raise LookupError(f"resources for scene {scene_id} are not resident")
    scene = snapshot.scenes[scene_id]
    if operation == "scene":
        return scene.summary()
    if operation == "areas":
        if scene.business_areas is None:
            raise LookupError(f"scene {scene_id} has no indexed business areas")
        return scene.business_areas.detail()
    if operation in ("mark-regions", "mark-region-at"):
        from scene_mark_regions import mark_regions

        mark = scene.components.get("mark")
        if mark is None:
            raise LookupError(f"{scene.entry.directory}/mark.xml: not loaded")
        regions = mark_regions(mark, scene.business_areas)
        source = {"scene_id": scene_id, "sources": list(scene.mark_source.values())}
        if operation == "mark-regions":
            return {**source, "regions": regions}
        from mark_region_query import query_mark_region

        x, y, z = (_field(request, axis, (int, float)) for axis in ("x", "y", "z"))
        type_code = _field(request, "type_code", (int,)) if "type_code" in request else 0
        return {**source, **query_mark_region(regions, x, y, z, type_code)}
    if operation == "mesh-adjacency":
        mesh_id = _field(request, "mesh_id", (str,))
        face_index = _field(request, "face_index", (int,))
        return snapshot.mesh_face(scene_id, mesh_id, face_index)
    if operation == "mesh-doors":
        mesh_id = _field(request, "mesh_id", (str,))
        return snapshot.mesh_doors(scene_id, mesh_id)
    if operation == "mesh-logic":
        mesh_id = _field(request, "mesh_id", (str,))
        face_index = _field(request, "face_index", (int,))
        return snapshot.mesh_logic(scene_id, mesh_id, face_index)
    if operation == "navigation-relations":
        from scene_navigation_bindings import navigation_bindings

        return navigation_bindings(snapshot.navigation(scene_id))
    if operation == "marker":
        alias = _field(request, "alias", (str,))
        ordinal = _field(request, "index", (int,))
        return snapshot.point(scene_id, alias, ordinal)
    if operation == "travel-line":
        from travel_resource_index import mark_line_records

        alias = _field(request, "alias", (str,))
        if (mark := scene.components.get("mark")) is None:
            raise LookupError(f"{scene.entry.directory}/mark.xml: not loaded")
        return {"scene_id": scene_id, "alias": alias, "lines": mark_line_records(mark, {alias}),
                "sources": list(scene.mark_source.values())}
    if operation in ("refresh", "refresh-first-dispatch", "npc-free-point"):
        area_id = _field(request, "area_id", (int,))
        kind = _field(request, "kind", (str,))
        key = _field(request, "key", (int,))
        if kind not in ("npc", "still"):
            raise ValueError("refresh kind must be npc or still")
        if operation in ("refresh-first-dispatch", "npc-free-point"):
            if not refresh_templates:
                raise ValueError(f"{operation} requires --refresh-templates")
            dispatch = snapshot.first_refresh_dispatch(scene_id, area_id, kind, key,
                                                       request.get("candidate_draws", []), request.get("marker_draws", []),
                                                       direction_draws=request.get("direction_draws"))
            if operation == "refresh-first-dispatch":
                return dispatch
            from npc_free_point import has_verified_type_two_registration, replay_npc_free_point

            if kind != "npc":
                raise ValueError("npc-free-point requires kind npc")
            index = _field(request, "attempt_index", (int,))
            occupancy = _field(request, "occupancy", (dict,))
            if len(dispatch["records"]) != 1 or not 0 <= index < len(dispatch["records"][0]["attempts"]):
                raise ValueError("npc-free-point needs one refresh row and an available attempt_index")
            selected = dispatch["records"][0]["attempts"][index]
            type_two = has_verified_type_two_registration(
                selected["arguments"]["template_id"], snapshot.data.main.manager.tables)
            return {"scope": "offline_npc_free_point", "scene_id": scene_id, "area_id": area_id, "key": key,
                    "attempt_index": index, "placement": replay_npc_free_point(
                        scene.navigation, selected, occupancy, request.get("dummy_result"), type_two_dummy=type_two)}
        return snapshot.query(scene_id, area_id, kind, key, include_templates=refresh_templates)
    x = _field(request, "x", (int, float))
    z = _field(request, "z", (int, float))
    return _height(scene, x, z)


def _status(snapshot, configuration):
    scenes = {
        scene_id: {"state": "ready" if "mark" in scene.components and scene.navigation is not None else "failed",
                   "directory": scene.entry.directory, "missing": scene.missing,
                   "component_errors": scene.component_errors, "navigation_error": scene.navigation_error}
        for scene_id, scene in snapshot.scenes.items()
    }
    ready = sum(scene["state"] == "ready" for scene in scenes.values())
    state = "ready" if ready == len(scenes) and ready else "degraded" if ready else "failed"
    result = {"state": state, "ready_scenes": ready, "scenes": scenes}
    if configuration is not None:
        result["configuration"] = configuration["entry"]
        result["world_root"] = configuration["world_root_in_payload"]
    return result


def _area_entry_fixture(snapshot, by_scene_id, request):
    from read_table import parse_int
    from scene_mark_regions import mark_regions, replay_area_entry

    scene_id = _field(request, "scene_id", (int,))
    area_id = _field(request, "area_id", (int,))
    actor_id = _field(request, "test_actor_id", (int,))
    if scene_id not in by_scene_id:
        raise LookupError(f"resources for scene {scene_id} are not resident")
    entry, scene = by_scene_id[scene_id]
    row = dict(scene.business_areas.registered).get(area_id) if scene.business_areas else None
    if row is None or 980 <= area_id <= 989 or (len(row.cells) > 23 and parse_int(row.cells[23] or "0") != 0):
        raise ValueError("fixture requires a registered ordinary area with no scene transfer")
    positions = []
    for item in _field(request, "positions", (list,)):
        if type(item) is not dict:
            raise ValueError("fixture positions must be objects")
        x = _field(item, "x", (int, float))
        z = _field(item, "z", (int, float))
        candidate = _field(item, "candidate", (int, type(None)))
        positions.append((_height(scene, x, z), candidate))
    regions = mark_regions(scene.components["mark"], scene.business_areas)
    return replay_area_entry(regions, area_id, entry["instance_id"], actor_id, positions)


def _archive_version(path):
    stat = path.stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


def _read_on_demand(snapshot, mount, version, definition, by_directory):
    try:
        directory = resource_path(definition["directory"] or "")
    except ValueError:
        directory = None
    if (resident := by_directory.get(directory)) is not None:
        scene = snapshot.reuse_scene_resource_set(resident, definition)
        return {"status": "resources_loaded", "cache_state": "reused_directory",
                "cached_from_scene_id": resident.entry.scene_id,
                "attempts": [], "navigation_requests": scene.navigation.requests}, scene
    if version is not None and _archive_version(mount.root) != version:
        raise ValueError("resource archive changed since startup")
    try:
        with WorldResources(mount.root, "scn", archive_prefix=mount.archive_prefix) as resources:
            report, scene = snapshot.read_scene_resource_set(resources, definition)
    except TarError as exc:
        raise ValueError(f"cannot reopen scene resource archive: {exc}") from exc
    if version is not None and _archive_version(mount.root) != version:
        raise ValueError("resource archive changed during the scene read")
    return {**report, "cache_state": "read_archive" if version is not None else "read_directory"}, scene


def callback_fixture_cases():
    from compiled_callback import FIXTURE_CASES
    return FIXTURE_CASES


class CheckpointSession:
    def __init__(self, path, restored):
        self.path = path
        self.process_id = uuid4().hex
        self.saved = restored
        self.pending = {identity for identity, row in restored.items() if row.state == "present"}
        self.placements = {}

    def activate(self, lifecycle, identity):
        if identity not in self.pending:
            raise LifecycleError("saved_actor_unavailable")
        handle = lifecycle.create(identity)
        self.pending.remove(identity)
        self.placements[handle] = self.saved[identity].placement
        return _handle_data(handle, self)

    def save(self, lifecycle):
        records = {}
        for identity, generation, actor in lifecycle.generation_records():
            if identity in self.pending:
                records[identity] = self.saved[identity]
            elif actor is None:
                records[identity] = SavedActor(identity, generation, "removed")
            else:
                placement = actor.placement
                saved = (SavedPlacement(placement.scene.scene_id, placement.xyz) if placement is not None
                         else self.placements.get(actor.handle))
                records[identity] = SavedActor(identity, generation, "present", saved)
        receipt = write_checkpoint(self.path, records)
        self.saved = records
        return {"saved_records": len(records), "receipt": receipt}


def _handle_data(handle, checkpoint):
    data = asdict(handle)
    if checkpoint is not None:
        data["process_id"] = checkpoint.process_id
    return data


def _actor_data(actor, checkpoint):
    return {"handle": _handle_data(actor.handle, checkpoint),
            "placement": asdict(actor.placement) if actor.placement is not None else None}


def _actor_query(snapshot, lifecycle, instances, request, operation, checkpoint):
    if lifecycle is None:
        raise LifecycleError("synthetic_actors_disabled")
    if operation == "actor.create":
        identity = _field(request, "identity", (str,))
        if checkpoint is not None and identity in checkpoint.pending:
            raise LifecycleError("saved_actor_pending")
        return _handle_data(lifecycle.create(identity), checkpoint)
    if operation in ("actor.save", "actor.verify_saved", "actor.saved", "actor.activate"):
        if checkpoint is None:
            raise LifecycleError("checkpoint_disabled")
        if operation == "actor.save":
            return checkpoint.save(lifecycle)
        if operation == "actor.verify_saved":
            return verify_checkpoint(checkpoint.path, request.get("sha256"))
        identity = _field(request, "identity", (str,))
        if operation == "actor.activate":
            return checkpoint.activate(lifecycle, identity)
        record = checkpoint.saved.get(identity)
        if record is None:
            raise LifecycleError("saved_actor_unavailable")
        return asdict(record)
    if operation == "actor.members":
        scene_id = _field(request, "scene_id", (int,))
        instance = instances.get(scene_id)
        if instance is None:
            raise LifecycleError("scene_not_ready")
        return {"scene": asdict(instance),
                "members": [_handle_data(handle, checkpoint) for handle in lifecycle.members(instance)]}
    if operation not in ("actor.get", "actor.enter", "actor.remove", "actor.place_saved"):
        raise ValueError(f"unsupported operation: {operation}")
    ref = _field(request, "handle", (dict,))
    if checkpoint is not None and ref.get("process_id") != checkpoint.process_id:
        raise LifecycleError("stale_process")
    handle = Handle(_field(ref, "identity", (str,)), _field(ref, "generation", (int,)))
    if operation == "actor.get":
        return _actor_data(lifecycle.get(handle), checkpoint)
    if operation == "actor.remove":
        result = lifecycle.remove(handle)
        if checkpoint is not None:
            checkpoint.placements.pop(handle, None)
        return {"status": result}

    # Resolve the current generation before inspecting the requested destination.
    lifecycle.get(handle)
    if operation == "actor.place_saved":
        if checkpoint is None:
            raise LifecycleError("checkpoint_disabled")
        saved = checkpoint.placements.get(handle)
        if saved is None:
            raise LifecycleError("saved_placement_unavailable")
        scene_id = saved.scene_id
    else:
        scene_id = _field(request, "scene_id", (int,))
    instance = instances.get(scene_id)
    if instance is None:
        raise LifecycleError("scene_not_ready")
    if operation == "actor.place_saved":
        x, y, z = saved.xyz
        evidence = {}
    else:
        alias = _field(request, "alias", (str,))
        ordinal = _field(request, "index", (int,))
        marker = snapshot.point(scene_id, alias, ordinal)["point"]
        if marker is None or marker["position"] is None:
            raise LifecycleError("marker_position_unavailable")
        x, y, z = marker["position"]
        evidence = {"marker": {"alias": alias, "index": ordinal}}
    try:
        ground = _height(snapshot.scenes[scene_id], x, z)
    except (ValueError, LookupError) as exc:
        raise LifecycleError("terrain_position_unavailable") from exc
    actor = lifecycle.enter(handle, Placement(instance, (x, y, z)))
    return {**_actor_data(actor, checkpoint), **evidence, "terrain_height": ground["height"]}


def run(source, scene_ids, request_stream, response_stream, *, from_config=False, service="world",
        synthetic_actors=False, checkpoint_path=None, restore_actors=False, startup_callback_fixture=None,
        trace_navigation=False, refresh_templates=False, configured_preload=False, offline_clock=False,
        offline_scene_timer=False, offline_event_watch=None, on_demand_resources=False, offline_door_state=False,
        offline_first_refresh=False, offline_gameplay=False):
    """Close the data mount before announcing readiness and consuming any request."""
    def send(message):
        line = json.dumps(message, ensure_ascii=True, allow_nan=False)
        response_stream.write(line + "\n")
        response_stream.flush()

    checkpoint = None
    restored_receipt = None
    if checkpoint_path is not None:
        if Path(source).resolve() == checkpoint_path.resolve():
            raise ValueError("checkpoint destination must differ from the input archive")
        try:
            restored, restored_receipt = read_checkpoint_with_receipt(checkpoint_path) if restore_actors else ({}, None)
        except CheckpointError as exc:
            send({"event": "startup", "state": "failed", "ready_scenes": 0, "scenes": {},
                  "error": exc.code, "detail": str(exc)})
            return 1
        checkpoint = CheckpointSession(checkpoint_path, restored)

    namespaces = ("mb", "dynamicmb", "script", "scn")
    if from_config:
        mount, configuration = open_configured_world(source, namespaces, service=service)
    else:
        mount, configuration = WorldResources(source, namespaces), None
    version = _archive_version(mount.root) if on_demand_resources and not mount.root.is_dir() else None
    host = None
    if configured_preload:
        from preload_refresh import configured_host_type, load_routed_preload

        host = configured_host_type(configuration)
        if host["status"] != "known":
            rejected = load_routed_preload(None, None, host)
            send({"event": "startup", "state": "failed", "ready_scenes": 0, "scenes": {},
                  "configured_preload": rejected})
            return 1
    offline_door_state = offline_door_state or offline_first_refresh
    main_ids = REFRESH_TEMPLATE_TABLES if refresh_templates or offline_first_refresh else ()
    if offline_door_state:
        main_ids = tuple(dict.fromkeys((*main_ids, *DOOR_TEMPLATE_TABLES)))
    if offline_scene_timer:
        main_ids = tuple(dict.fromkeys((*main_ids, 23)))
    dynamic_ids = ()
    if offline_gameplay:
        from gameplay_runtime import GAMEPLAY_TABLES

        main_ids = tuple(dict.fromkeys((*main_ids, *GAMEPLAY_TABLES, 23, 1021, 1681)))
        dynamic_ids = (22,)
    with mount as resources:
        settings = {"character_encoding": configuration["character_encoding"]} if configuration is not None else {}
        snapshot = WorldSnapshot.load(resources, scene_ids=scene_ids, query_scene_ids=scene_ids,
                                      navigation=True, main_ids=main_ids,
                                      dynamic_ids=dynamic_ids, trace_navigation=trace_navigation,
                                      preload_host=host, retain_configured_scenes=configured_preload,
                                      **settings)
        event_table = None
        if offline_event_watch is not None:
            from world_event_reload import WorldEventReload

            event_table = WorldEventReload(resources)

    status = _status(snapshot, configuration)
    by_instance, by_scene_id, by_directory = {}, {}, {}
    first_refresh_objects = {}
    constructed_scene_states = {}
    scene_temp_states = {}
    scene_variants = {}

    def register_scene(row, scene, objects=None):
        instance_id = len(by_instance) + 1
        entry = {key: row[key] for key in ("scene_id", "scene_row", "scene_row_index", "scene_table_path")}
        entry["instance_id"] = instance_id
        by_instance[instance_id] = (entry, scene)
        by_scene_id.setdefault(row["scene_id"], (entry, scene))
        if configured_preload:
            from pixel_script_vm import ScriptVariant
            from resident_scene_timer import SceneTempState

            scene_temp_states[instance_id] = SceneTempState()
            scene_variants[instance_id] = ScriptVariant()
        if on_demand_resources:
            by_directory.setdefault(scene.entry.directory, scene)
        if offline_door_state and scene.door_state is None:
            scene.door_state = SceneDoorState(scene.navigation)
        if offline_first_refresh:
            first_refresh_objects[instance_id] = objects if objects is not None else SceneRefreshObjects()
        return entry

    if (preload := snapshot.configured_preload) is not None:
        status["configured_preload"] = {
            "status": preload["status"], "host_type": preload["host_type"],
            "candidates": [
                {"scene_id": row["scene_id"], "scene_row": row["scene_row"],
                 "resource_status": row["resource_load"]["status"],
                 **{key: row["resource_load"][key] for key in ("path", "reason") if key in row["resource_load"]}}
                for row in preload["candidates"]
            ],
        }
        if preload["status"] not in ("resources_loaded", "resource_load_failed"):
            status["state"] = "failed"
            status["ready_scenes"] = 0
            for scene in status["scenes"].values():
                scene["state"] = "withheld"
        elif preload["status"] == "resource_load_failed" and status["ready_scenes"]:
            status["state"] = "degraded"
        entries = []
        if status["state"] != "failed":
            entries.extend(register_scene(row, scene) for row, scene in snapshot.configured_scenes)
        status["resource_instances"] = entries
        if on_demand_resources:
            status["on_demand_resources"] = []
    instances = {scene_id: SceneInstance(scene_id, "local")
                 for scene_id, scene in status["scenes"].items() if scene["state"] == "ready"}
    watermarks = None if checkpoint is None else {key: row.generation for key, row in checkpoint.saved.items()}
    lifecycle = SyntheticLifecycle(instances.values(), generation_watermarks=watermarks) if synthetic_actors else None
    if lifecycle is not None:
        status["synthetic_instances"] = [asdict(instance) for instance in instances.values()]
    clock = None
    timer = None
    watch = None
    event_runtime = None
    if offline_clock and status["state"] != "failed":
        from resident_world_clock import LOGIC_STEP_MS, ResidentWorldClock

        clock = ResidentWorldClock()
        status["offline_clock"] = clock.result("ready")
        if offline_scene_timer:
            from resident_scene_timer import ResidentSceneTimer

            timer = ResidentSceneTimer(snapshot, by_instance, temp_states=scene_temp_states, lifecycle=lifecycle)
            status["offline_scene_timer"] = timer.summary()
        if event_table is not None:
            from world_event_reload import ResidentEventWatch

            watch = ResidentEventWatch(event_table, offline_event_watch, interval_steps=60_000 // LOGIC_STEP_MS)
            status["offline_event_watch"] = watch.summary()
    if checkpoint is not None:
        status["checkpoint"] = {"process_id": checkpoint.process_id, "restored_records": len(checkpoint.saved)}
        if restored_receipt is not None:
            status["checkpoint"]["restored_receipt"] = restored_receipt
    if startup_callback_fixture is not None:
        probe = {"case": startup_callback_fixture, "phase": "after_scene_initialization"}
        if status["state"] == "failed":
            probe["state"] = "skipped_no_ready_scene"
        else:
            try:
                from compiled_callback import run_fixture
                diagnostics = run_fixture(startup_callback_fixture)
                probe["state"] = "called" if diagnostics["callback"]["call_count"] else "not_called"
                probe["diagnostics"] = diagnostics
            except Exception as exc:
                # This optional test probe does not own scene availability.
                probe.update(state="probe_failed", error=type(exc).__name__, detail=str(exc))
        status["startup_callback_fixture"] = probe
    send({"event": "startup", **status})
    if status["state"] == "failed":
        return 1
    script_timers = []
    script_timer_ids = count(1)

    def execute_vm_request(request, *, queue_timers, step):
        from pixel_script_vm import ScriptVariant, WorldScriptHost, execute_script

        script_path = request.get("script_path")
        script_key = request.get("script_key")
        scripts = snapshot.data.scripts
        if not script_path:
            if not isinstance(script_key, str) or not script_key:
                raise ValueError("script-vm-exec requires script_path or script_key")
            target_stem = script_key.lower()
            matched = sorted(
                path for path in scripts
                if path.lower().endswith(".c") and PurePosixPath(path).stem.lower() == target_stem
            )
            if not matched:
                raise LookupError(f"no .c script matching script_key {script_key!r}")
            if len(matched) > 1:
                raise ValueError(f"ambiguous script_key {script_key!r}: {matched}")
            script_path = matched[0]
        elif script_path not in scripts:
            raise LookupError(f"no resident script at {script_path!r}")

        func_name = _field(request, "function", (str,))
        args = request.get("args", [])
        if not isinstance(args, list):
            raise ValueError("args must be a list")
        host_state = request.get("host_state") or {}
        if not isinstance(host_state, dict):
            raise ValueError("host_state must be an object")

        if queue_timers and (clock is None or request.get("scene_id") is None):
            raise ValueError("queue_timers requires --offline-clock and a resident scene_id")
        host_scenes = {}
        scene_id = request.get("scene_id")
        bound_instance = None
        if scene_id is not None:
            if scene_id not in by_scene_id:
                raise LookupError(f"no resident scene for scene_id {scene_id}")
            entry, _ = by_scene_id[scene_id]
            bound_instance = entry["instance_id"]
            for slot_k, slot_v in (host_state.get("temp_slots") or {}).items():
                scene_temp_states[bound_instance].set_word(int(slot_k), int(slot_v))
            host_scenes[scene_id] = {
                "scene_excel_id": host_state.get("scene_excel_id", scene_id),
                "temp_state": scene_temp_states[bound_instance],
                "variant": scene_variants[bound_instance],
                "portals": host_state.get("portals", {}),
                "alive_alias_counts": host_state.get("alive_alias_counts", {}),
                **(
                    {"player_gids": host_state["player_gids"]}
                    if "player_gids" in host_state else {}
                ),
            }
        for extra_sid, extra_cfg in (host_state.get("scenes") or {}).items():
            esid = int(extra_sid)
            ecfg = dict(extra_cfg)
            if esid in by_scene_id:
                e_entry, _ = by_scene_id[esid]
                ecfg.setdefault("temp_state", scene_temp_states[e_entry["instance_id"]])
                ecfg.setdefault("variant", scene_variants[e_entry["instance_id"]])
            else:
                ecfg.setdefault("temp_state", {})
                ecfg.setdefault("variant", ScriptVariant())
            host_scenes[esid] = ecfg

        raw_players = host_state.get("players") or {}
        players = {int(k): v for k, v in raw_players.items()}
        raw_npcs = host_state.get("npcs") or {}
        npcs = {int(k): v for k, v in raw_npcs.items()}
        raw_cha_map = host_state.get("cha_to_player") or {}
        cha_to_player = {int(k): int(v) for k, v in raw_cha_map.items()}
        effective_key = script_key or PurePosixPath(script_path).stem
        host = WorldScriptHost(
            snapshot.data.main.manager,
            dynamic_tables=snapshot.data.dynamic.manager,
            scenes=host_scenes,
            players=players,
            npcs=npcs,
            cha_to_player=cha_to_player,
            server_index=int(host_state.get("server_index", 9 if service == "trade" else 1)),
            current_script_key=effective_key,
            current_script_id=int(host_state.get("script_id", 0)),
            current_time=int(host_state.get("current_time", 0)),
            tick_count=int(host_state.get("tick_count", 0)),
            constants=host_state.get("constants"),
        )
        vm_result = execute_script(
            scripts, script_path, func_name, args,
            host=host, defines=host_state.get("defines"),
        )
        result = {
            "scope": "offline_pixel_script_vm",
            "scene_id": scene_id,
            "instance_id": bound_instance,
            "script_key": effective_key,
            **vm_result,
        }
        if queue_timers:
            jobs = []
            for timer in vm_result["effects"]["timers"]:
                if timer["module"].lower() != effective_key.lower() or timer["delay_steps"] <= 0:
                    raise ValueError("queued script timers require the current module and a positive delay")
                callback = {
                    "script_path": script_path,
                    "script_key": effective_key,
                    "function": timer["function"],
                    "args": timer["args"],
                    "scene_id": scene_id,
                    "host_state": {key: value for key, value in host_state.items() if key != "temp_slots"},
                }
                jobs.append((step + timer["delay_steps"], next(script_timer_ids), callback))
            for job in jobs:
                heappush(script_timers, job)
            result["queued_timers"] = [
                {"timer_id": timer_id, "due_step": due, "function": callback["function"]}
                for due, timer_id, callback in jobs
            ]
        return result

    for line in request_stream:
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError("request must be a JSON object")
            operation = _field(request, "op", (str,))
            if operation == "shutdown":
                send({"ok": True, "result": {"state": "stopped"}})
                break
            if operation == "status":
                result = status
            elif operation == "area-entry-fixture" and configured_preload:
                result = _area_entry_fixture(snapshot, by_scene_id, request)
            elif operation == "world-step" and clock is not None:
                sample = _field(request, "tick_ms", (int,))
                stopped = _field(request, "stopped", (bool,)) if "stopped" in request else False
                paused = _field(request, "paused", (bool,)) if "paused" in request else False
                first = _field(request, "first_sample_ms", (int,)) if "first_sample_ms" in request else None
                cap = _field(request, "cap_sample_ms", (int,)) if "cap_sample_ms" in request else None
                result = clock.advance(sample, stopped=stopped, paused=paused, first_sample=first, cap_sample=cap)
                if timer is not None:
                    dispatched = timer.observe(sample, result, first_sample=first)
                    status["offline_scene_timer"] = timer.summary()
                    result["offline_scene_timer"] = {**status["offline_scene_timer"], "dispatch": dispatched}
                if offline_gameplay and configured_preload:
                    dispatch = []
                    while (result["world_steps"] and script_timers
                           and script_timers[0][0] <= clock.world_steps):
                        due, timer_id, callback = heappop(script_timers)
                        item = {"timer_id": timer_id, "due_step": due, "function": callback["function"]}
                        try:
                            item["result"] = execute_vm_request(callback, queue_timers=True, step=due)
                        except (LookupError, ValueError, PixelScriptError) as exc:
                            item.update(error=type(exc).__name__, detail=str(exc))
                        dispatch.append(item)
                    result["script_vm_timers"] = {"pending": len(script_timers), "dispatch": dispatch}
                if watch is not None and (checkup := watch.advance(result)) is not None:
                    status["offline_event_watch"] = watch.summary()
                    result["event_table_check"] = checkup
                if result["world_steps"]:
                    result["resident_instances"] = [
                        {**entry, "region_count": len(scene.business_areas.effective_ids) if scene.business_areas else None}
                        for entry, scene in by_instance.values()
                    ]
                status["offline_clock"] = clock.result(result["state"])
            elif operation == "world-event-cell" and watch is not None:
                event_id = _field(request, "event_id", (int,))
                column = _field(request, "column", (int,))
                result = watch.event_table.cell(event_id, column)
            elif operation in ("world-event-plan", "world-event-end-index", "world-event-phase-index",
                               "world-event-notice-index") and watch is not None:
                event_ids = request.get("event_ids", [])
                if not isinstance(event_ids, list) or any(type(event_id) is not int for event_id in event_ids):
                    raise ValueError("event_ids must be an array of integers")
                if operation == "world-event-plan":
                    at = datetime.fromisoformat(_field(request, "at", (str,)))
                    result = watch.event_table.plan(event_ids, at)
                elif operation == "world-event-notice-index":
                    from world_event_notices import AREA_TABLE, world_event_notice_index

                    areas = snapshot.data.main.manager.tables.get(AREA_TABLE)
                    result = world_event_notice_index(watch.event_table.active, event_ids, areas=areas)
                    result["active_mtime_seconds"] = watch.event_table.mtime
                else:
                    from world_event_scripts import world_event_end_index, world_event_phase_index

                    index = world_event_end_index if operation == "world-event-end-index" else world_event_phase_index
                    result = index(snapshot.data, event_ids, events=watch.event_table.active)
                    result["active_mtime_seconds"] = watch.event_table.mtime
            elif operation in ("world-event-runtime-init", "world-event-runtime-state",
                               "world-event-runtime-transition", "world-event-runtime-reconcile") and watch is not None:
                from world_event_runtime import WorldEventRuntime

                if operation == "world-event-runtime-init":
                    at = datetime.fromisoformat(_field(request, "at", (str,)))
                    event_ids = request.get("event_ids")
                    event_runtime = WorldEventRuntime()
                    result = event_runtime.initialize(watch.event_table.active, at, event_ids=event_ids)
                else:
                    if event_runtime is None:
                        raise LookupError("world-event runtime is not initialized")
                    if operation == "world-event-runtime-state":
                        result = event_runtime.state(request.get("event_ids"))
                    elif operation == "world-event-runtime-transition":
                        event_id = _field(request, "event_id", (int,))
                        target_state = _field(request, "state", (int,))
                        result = event_runtime.transition(event_id, target_state)
                    else:
                        at = datetime.fromisoformat(_field(request, "at", (str,)))
                        result = event_runtime.reconcile(
                            watch.event_table.active, at, event_ids=request.get("event_ids"),
                        )
                result["active_mtime_seconds"] = watch.event_table.mtime
            elif operation == "startup-script-dependencies" and configured_preload:
                from startup_script_dependencies import startup_script_dependencies

                scene_id = _field(request, "scene_id", (int,)) if "scene_id" in request else None
                result = startup_script_dependencies(snapshot.configured_preload.get("script_requests"),
                    snapshot.data.scripts, snapshot.data.script_sources, scene_id=scene_id,
                    visible_paths=set(snapshot.data.script_paths))
            elif operation == "load-scene-resources" and on_demand_resources:
                scene_id = _field(request, "scene_id", (int,))
                initialize = request.get("initialize", False)
                seed = request.get("seed", 0)
                if type(initialize) is not bool or type(seed) is not int:
                    raise ValueError("invalid scene construction option")
                if initialize and not offline_first_refresh:
                    raise ValueError("scene construction requires --offline-first-refresh")
                result = {"scope": "offline_on_demand_scene_resources", "scene_id": scene_id}
                if (resident := by_scene_id.get(scene_id)) is not None:
                    result.update(state="already_resident", instance=resident[0], resource_load=None)
                    if initialize:
                        result["construction"] = resident[0].get("construction_state", "resources_only")
                else:
                    definition = snapshot.scene_definition(scene_id, host)
                    route = definition["native_route"]
                    result.update(state=route, definition=definition, resource_load=None, instance=None)
                    if route == "eligible_for_construction":
                        report, scene = _read_on_demand(snapshot, mount, version, definition, by_directory)
                        result.update(state=report["status"], resource_load=report)
                        if scene is not None:
                            objects = None
                            if initialize:
                                from scene_construction import construct_scene

                                construction, objects = construct_scene(snapshot.data, scene, definition,
                                                                         len(by_instance) + 1, seed)
                            entry = register_scene(definition, scene, objects)
                            snapshot.scenes[scene_id] = scene
                            status["resource_instances"].append(entry)
                            status["on_demand_resources"].append(entry)
                            result["instance"] = entry
                            if initialize:
                                from resident_scene_state import ResidentSceneState

                                entry["construction_state"] = "initialized"
                                result["construction"] = construction
                                constructed_scene_states[entry["instance_id"]] = ResidentSceneState(
                                    scene, objects)
            elif operation == "scene-state-enter-saved" and offline_first_refresh:
                from resident_scene_state import admit_saved_character

                fallback = None
                if "fallback" in request:
                    fallback_request = _field(request, "fallback", (dict,))
                    fallback = (_field(fallback_request, "scene_id", (int,)),
                                _field(fallback_request, "xyz", (list,)))
                worlds = {scene_id: constructed_scene_states[entry["instance_id"]]
                          for scene_id, (entry, _) in by_scene_id.items()
                          if entry["instance_id"] in constructed_scene_states}
                admission = admit_saved_character(
                    worlds, bytes.fromhex(_field(request, "blob_hex", (str,))),
                    character_id=_field(request, "character_id", (int,)),
                    account_id=_field(request, "account_id", (int,)), fallback=fallback)
                entry, _ = by_scene_id[admission["scene_id"]]
                result = {"scope": "offline_constructed_scene_state", "instance_id": entry["instance_id"], **admission}
            elif operation in ("scene-state-enter", "scene-state-move", "scene-state-leave",
                               "scene-state-members", "scene-state-nearby") and offline_first_refresh:
                instance_id = _field(request, "instance_id", (int,))
                if instance_id not in constructed_scene_states:
                    raise LookupError("instance has not completed world construction")
                world = constructed_scene_states[instance_id]
                if operation == "scene-state-enter":
                    player = world.enter(_field(request, "character_id", (int,)), request.get("xyz"))
                    result = {"player": player}
                elif operation == "scene-state-members":
                    result = {"members": world.members()}
                else:
                    member_id = _field(request, "member_id", (int,))
                    if operation == "scene-state-move":
                        result = {"player": world.move(member_id, request.get("xyz"))}
                    elif operation == "scene-state-leave":
                        result = {"player": world.leave(member_id)}
                    else:
                        result = world.nearby(member_id, _field(request, "radius", (int, float)))
                result = {"scope": "offline_constructed_scene_state", "instance_id": instance_id, **result}
            elif operation in ("scene-first-refresh", "area-first-refresh", "scene-refresh-objects") and offline_first_refresh:
                scene_id = _field(request, "scene_id", (int,))
                area_id = _field(request, "area_id", (int,))
                entry, scene = by_scene_id[scene_id]
                objects = first_refresh_objects[entry["instance_id"]]
                if operation == "scene-first-refresh":
                    kind = _field(request, "kind", (str,))
                    if kind not in ("still", "npc"):
                        raise ValueError("first-refresh kind must be still or npc")
                    key = _field(request, "key", (int,))
                    fixture_id = request.get("fixture_navigation_id")
                    reject_space = request.get("reject_space", False)
                    if type(fixture_id) not in (int, type(None)) or type(reject_space) is not bool:
                        raise ValueError("invalid first-refresh fixture argument")
                    dispatch = snapshot.first_refresh_dispatch(scene_id, area_id, kind, key,
                                                               request.get("candidate_draws", []), request.get("marker_draws", []),
                                                               direction_draws=request.get("direction_draws"))
                    result = objects.initialize(dispatch, snapshot.data.main.manager, scene.door_state,
                                                fixture_navigation_id=fixture_id, reject_space=reject_space,
                                                navigation_bundle=scene.navigation)
                elif operation == "area-first-refresh":
                    seed = request.get("seed", 0)
                    if type(seed) is not int:
                        raise ValueError("first-refresh seed must be an integer")
                    result = snapshot.area_first_refresh(scene_id, area_id, objects, scene.door_state, seed)
                else:
                    result = objects.query(area_id)
                result = {"scope": "offline_scene_first_refresh", "instance_id": entry["instance_id"], **result}
            elif operation in ("mesh-door-state", "mesh-door-set", "still-door-init") and offline_door_state:
                scene_id = _field(request, "scene_id", (int,))
                if scene_id not in by_scene_id:
                    raise LookupError(f"no resident scene for scene_id {scene_id}")
                entry, scene = by_scene_id[scene_id]
                if operation == "still-door-init":
                    area_id = _field(request, "area_id", (int,))
                    key = _field(request, "key", (int,))
                    dispatch = snapshot.first_refresh_dispatch(scene_id, area_id, "still", key,
                                                               request.get("candidate_draws", []), request.get("marker_draws", []),
                                                               direction_draws=request.get("direction_draws"))
                    projection = initial_still_door_request(dispatch, snapshot.data.main.manager)
                    door = scene.door_state.door_by_name(projection["name"], closed=projection["closed"])
                    result = {"instance_id": entry["instance_id"], "request": projection, "door": door}
                else:
                    mesh_id = _field(request, "mesh_id", (str,))
                    name = _field(request, "name", (str,))
                    closed = _field(request, "closed", (bool,)) if operation == "mesh-door-set" else None
                    result = {"scope": "offline_instance_door_state", "scene_id": scene_id,
                              "instance_id": entry["instance_id"], **scene.door_state.door(mesh_id, name, closed=closed)}
            elif operation == "scene-temp-word" and configured_preload:
                if ("instance_id" in request) == ("scene_id" in request):
                    raise ValueError("scene-temp-word requires exactly one of instance_id or scene_id")
                field, index = ("instance_id", by_instance) if "instance_id" in request else ("scene_id", by_scene_id)
                identity = _field(request, field, (int,))
                if identity not in index:
                    raise LookupError(f"no resident scene for {field} {identity}")
                slot = _field(request, "slot", (int,))
                if not 0 <= slot < 100:
                    raise ValueError("scene temp word slot must be in 0..99")
                entry, _ = index[identity]
                state = scene_temp_states[entry["instance_id"]]
                result = {"scope": "offline_scene_temp_state", "instance_id": entry["instance_id"],
                          "scene_id": entry["scene_id"], "slot": slot, "value": state.word(slot),
                          "allocated": state.words is not None}
            elif operation == "scene-player-entry-schedule" and timer is not None:
                scene_id = _field(request, "scene_id", (int,))
                if scene_id not in by_scene_id:
                    raise LookupError(f"no resident scene for scene_id {scene_id}")
                player_identity = _field(request, "identity", (str,))
                tick_ms = _field(request, "tick_ms", (int,))
                entry, _ = by_scene_id[scene_id]
                submission = timer.schedule_player_entry(tick_ms, entry["instance_id"], player_identity)
                status["offline_scene_timer"] = timer.summary()
                result = {"scope": "offline_scene_player_entry_schedule", "scene_id": scene_id, **submission}
            elif operation == "scene-instance" and configured_preload:
                if ("instance_id" in request) == ("scene_id" in request):
                    raise ValueError("scene-instance requires exactly one of instance_id or scene_id")
                field, index = ("instance_id", by_instance) if "instance_id" in request else ("scene_id", by_scene_id)
                identity = _field(request, field, (int,))
                if identity not in index:
                    raise LookupError(f"no resident scene for {field} {identity}")
                entry, scene = index[identity]
                result = {**entry, "scene": scene.summary()}
                if timer is not None:
                    result["timer_observation"] = timer.observation_for(entry["instance_id"])
            elif operation in ("player-save-encode", "player-save-decode-land"):
                import hashlib
                from player_save_codec import decode_player_save, encode_player_save, resolve_player_landing

                if operation == "player-save-encode":
                    scene_id = request.get("scene_id")
                    xyz = request.get("xyz")
                    if "handle" in request:
                        if lifecycle is None:
                            raise LifecycleError("synthetic_actors_disabled")
                        ref = _field(request, "handle", (dict,))
                        if checkpoint is not None and ref.get("process_id") != checkpoint.process_id:
                            raise LifecycleError("stale_process")
                        handle = Handle(_field(ref, "identity", (str,)), _field(ref, "generation", (int,)))
                        actor = lifecycle.get(handle)
                        if actor.placement is None:
                            raise LifecycleError("actor_not_placed")
                        scene_id = actor.placement.scene.scene_id
                        xyz = actor.placement.xyz
                    raw_atbs = request.get("safe_atbs")
                    safe_atbs = {int(k): v for k, v in raw_atbs.items()} if isinstance(raw_atbs, dict) else raw_atbs
                    blob = encode_player_save(
                        only_id=request.get("only_id"),
                        account_id=request.get("account_id"),
                        scene_id=scene_id,
                        gzs_index=request.get("gzs_index"),
                        position_xyz=xyz,
                        total_play_time=request.get("total_play_time"),
                        last_leave_time=request.get("last_leave_time"),
                        safe_atbs=safe_atbs,
                    )
                    result = {
                        "scope": "offline_player_save_v11",
                        "blob_hex": blob.hex(),
                        "stream_bytes": len(blob),
                        "stream_sha256": hashlib.sha256(blob).hexdigest(),
                    }
                else:
                    blob = bytes.fromhex(_field(request, "blob_hex", (str,)))
                    decoded = decode_player_save(blob)
                    landing = resolve_player_landing(
                        snapshot, decoded,
                        fallback_scene_id=request.get("fallback_scene_id"),
                        fallback_xyz=request.get("fallback_xyz"),
                    )
                    result = {"scope": "offline_player_save_v11", "decoded": decoded, "landing": landing}
            elif operation in ("duoqi-score-flag", "zyt-init-tower", "zyt-record-kill",
                               "zyt-step-floor") and offline_gameplay and configured_preload:
                from gameplay_runtime import init_tower_floor, record_tower_kill, score_duoqi_flag, step_tower_floor

                scene_id = _field(request, "scene_id", (int,))
                if scene_id not in by_scene_id:
                    raise LookupError(f"no resident scene for scene_id {scene_id}")
                entry, _ = by_scene_id[scene_id]
                state = scene_temp_states[entry["instance_id"]]
                tables = snapshot.data.main.manager
                if operation == "duoqi-score-flag":
                    outcome = score_duoqi_flag(
                        tables, state,
                        ai_group=_field(request, "ai_group", (int,)),
                        area_id=_field(request, "area_id", (int,)),
                        has_flag=request.get("has_flag", True),
                    )
                elif operation == "zyt-init-tower":
                    outcome = init_tower_floor(
                        tables, state,
                        tower_id=_field(request, "tower_id", (int,)),
                        player_gids=_field(request, "player_gids", (list,)),
                    )
                elif operation == "zyt-record-kill":
                    outcome = record_tower_kill(state, require_kills=_field(request, "require_kills", (int,)))
                else:
                    raw_players = request.get("players_status")
                    players_status = ({int(k): v for k, v in raw_players.items()}
                                      if isinstance(raw_players, dict) else raw_players)
                    outcome = step_tower_floor(tables, state, players_status=players_status)
                result = {"scope": "offline_gameplay_runtime", "scene_id": scene_id,
                          "instance_id": entry["instance_id"], **outcome}
            elif operation == "script-vm-exec" and offline_gameplay and configured_preload:
                queue_timers = _field(request, "queue_timers", (bool,)) if "queue_timers" in request else False
                result = execute_vm_request(request, queue_timers=queue_timers,
                                            step=clock.world_steps if clock is not None else 0)
            elif operation.startswith("actor."):
                result = _actor_query(snapshot, lifecycle, instances, request, operation, checkpoint)
            else:
                result = _query(snapshot, request, operation, refresh_templates=refresh_templates)
            send({"ok": True, "result": result})
        except (LookupError, ValueError, OSError, PixelScriptError) as exc:
            send({"ok": False, "error": getattr(exc, "code", type(exc).__name__), "detail": str(exc)})
    return 0
