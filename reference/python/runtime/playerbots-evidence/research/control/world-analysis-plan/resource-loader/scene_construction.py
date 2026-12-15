"""Build and report a scene instance from resources already loaded by the host."""

from random import Random

from area_query import AreaQueryError
from first_refresh_dispatch import area_first_refresh
from scene_door_state import SceneDoorState
from scene_refresh_objects import SceneRefreshObjects
from startup_scripts import preload_script_requests


def _bind_request(request, instance_id):
    if request and "arguments" in request:
        instance, target = request["arguments"]
        return {**request, "arguments": [{**instance, "value": instance_id}, target]}
    return request


def construct_scene(world, scene, definition, instance_id, seed):
    """Return a construction receipt and its private object indexes."""
    areas = scene.business_areas
    if areas is None:
        raise ValueError("scene construction requires a resolved business-area list")
    queries = scene.prepare_queries(world)
    script_plan = preload_script_requests(world.main, world.scripts, world.script_sources, [definition],
                                          preload_returns=False)
    script = script_plan["scenes"][0] if script_plan["scenes"] else {}
    area_scripts = {request["area_id"]: request for request in script.get("area_requests", ())}
    scene_request = _bind_request(script.get("scene_request"), instance_id)
    objects = SceneRefreshObjects()
    doors = SceneDoorState(scene.navigation)
    area_rows = dict(areas.registered)
    area_index, area_list, processed = {}, [], []
    random = Random(seed)
    for area_id in areas.effective_ids:
        row = area_rows.get(area_id)
        if row is None:
            processed.append({"area_id": area_id, "state": "area_definition_missing"})
            continue
        area_index[area_id] = row
        events = ["area_index_registered"]
        try:
            refresh = area_first_refresh(queries, world.main, definition["scene_id"], area_id, scene.navigation,
                                         objects, doors, seed, random=random)
        except AreaQueryError as exc:
            refresh = {"state": exc.code, "detail": str(exc), "routes": []}
        events.append("first_refresh_returned")
        request = _bind_request(area_scripts.get(area_id), instance_id)
        events.append("area_script_request_projected")
        area_list.append(area_id)
        events.append("area_list_appended")
        processed.append({"area_id": area_id, "state": "registered", "definition_line": row.line,
                          "first_refresh": refresh, "script_request": request, "events": events})
    scene.door_state = doors
    return {
        "scope": "offline_scene_construction", "scene_id": definition["scene_id"], "instance_id": instance_id,
        "seed": seed, "script_projection_state": script_plan["state"], "scene_script_request": scene_request,
        "areas": processed, "area_index_ids": list(area_index), "area_list_ids": area_list,
    }, objects
