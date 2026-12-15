"""Replay archived startup requests against a synthetic script engine."""

from dataclasses import dataclass


@dataclass(frozen=True)
class EngineCase:
    name: str
    function_id: int | None = 0
    has_context: bool = True
    prepare: int = 0
    setters: tuple[int, int] = (0, 0)
    execute: int = 0
    enters_body: bool = True


CASES = (
    EngineCase("missing_connection", function_id=None),
    EngineCase("negative_slot", function_id=-1),
    EngineCase("missing_context", has_context=False),
    EngineCase("prepare_negative", prepare=-2),
    EngineCase("prepare_positive", prepare=1),
    EngineCase("first_argument_error", setters=(-1, 0)),
    EngineCase("second_argument_error", setters=(0, 1)),
    EngineCase("execute_error_before_entry", execute=2, enters_body=False),
    EngineCase("execute_error_after_entry", execute=2),
    EngineCase("success"),
)


def dispatch_callback(function_id, context, arguments):
    """Return the observed wrapper result for this ordinary synchronous path."""
    if function_id is None or function_id < 0 or context is None:
        return False
    if context.prepare(function_id) != 0:
        return True
    for index, value in enumerate(arguments):
        if context.set_dword(index, value) != 0:
            return False
    return context.execute(4) == 0


class FixtureContext:
    def __init__(self, case):
        self.case = case
        self.calls = []
        self.entered_body = False

    def prepare(self, function_id):
        result = self.case.prepare
        self.calls.append({"stage": "prepare", "function_id": function_id, "return": result})
        return result

    def set_dword(self, index, value):
        result = self.case.setters[index]
        self.calls.append({"stage": "set_argument", "index": index, "value": value, "return": result})
        return result

    def execute(self, mode):
        result = self.case.execute
        self.entered_body = self.case.enters_body
        self.calls.append({"stage": "execute", "mode": mode, "return": result})
        return result


def _request(events, request, case, auto_id=None):
    if "connection_key" not in request:
        return
    args = [auto_id if arg["name"] == "scene_auto_id" else arg["value"] for arg in request["arguments"]]
    state = request["state"]
    if state == "static_candidate":
        function_id = case.function_id
    else:
        function_id = -1 if state in ("disabled", "slot_absent") else None
    context = FixtureContext(case) if case.has_context else None
    result = dispatch_callback(function_id, context, args)
    events.append({"event": "script_request", "slot": request["slot"], "connection_key": request["connection_key"],
                   "arguments": args, "archive_binding_state": state, "fixture_function_id": function_id,
                   "wrapper_return": result, "engine_calls": context.calls if context else [],
                   "fixture_body_entered": context.entered_body if context else False})


def _replay(report, projection, case, *, dispatch=_request):
    events = []
    scenes = {(scene["scene_table_path"], scene["scene_row"]): scene for scene in projection["scenes"]}
    next_id = 901
    complete = True
    for candidate in report["candidates"]:
        scene_id = candidate["scene_id"]
        resources = candidate["resource_load"]["status"]
        if resources in ("skipped", "not_reached", "unresolved"):
            events.append({"event": "candidate_" + resources, "scene_table_id": scene_id})
            if resources == "unresolved":
                complete = False
            continue
        auto_id = next_id
        next_id += 1
        context = {"scene_table_id": scene_id, "fixture_scene_auto_id": auto_id}

        def record(name, **fields):
            events.append({"event": name, **context, **fields})

        record("scene_id_indexed")
        if resources == "native_missing_resource_assertion":
            record("resource_assertion_boundary")
            complete = False
            break
        if resources != "resources_loaded":
            record("candidate_resource_failed")
            record("candidate_id_rolled_back")
            continue
        scene = scenes[candidate["scene_table_path"], candidate["scene_row"]]
        if scene["area_state"] not in ("collected", "partial"):
            record("area_inputs_unavailable")
            complete = False
            continue
        record("resources_ready")
        dispatch(events, scene["scene_request"], case, auto_id)
        record("scene_base_built")
        for request in scene["area_requests"]:
            area = request["area_id"]
            record("area_id_indexed", area_id=area)
            record("first_refresh_returned", area_id=area)
            dispatch(events, request, case, auto_id)
            record("area_list_appended", area_id=area)
        for event in ("manager_assigned", "scene_list_appended", "scene_group_appended", "scene_load_success"):
            record(event)
    if complete:
        events.append({"event": "preload_returned"})
        if projection["server_request"] is not None:
            dispatch(events, projection["server_request"], case)
            events.append({"event": "startup_continued"})
    return {"case": case.name, "events": events}


def startup_dispatch_fixture(report):
    """Use real input rows with injected engine outcomes and synthesized lifecycle events."""
    projection = report.get("script_requests")
    result = {"scope": "synthetic_startup_script_dispatch", "cases": []}
    if projection is None or projection["state"] != "collected":
        return {**result, "state": "script_requests_unavailable"}
    return {**result, "state": "replayed", "cases": [_replay(report, projection, case) for case in CASES]}


def compiled_area_dispatch_fixture(report):
    from compiled_area_callback import CASES as compiled_cases, run_compiled_area_callback

    result = {"scope": "local_compiled_area_callback_fixture", "cases": []}
    projection = report.get("script_requests")
    if projection is None or projection["state"] != "collected":
        return {**result, "state": "script_requests_unavailable"}
    candidates = [request for scene in projection["scenes"] if scene["scene_id"] == 1
                  for request in scene["area_requests"] if request["area_id"] == 2124 and request["slot"] == 7
                  and request.get("connection_key") == "a_xx_kill_ogre" and request["state"] == "static_candidate"]
    if len(candidates) != 1:
        return {**result, "state": "area_request_unavailable"}
    target, = candidates
    for compiled_case in compiled_cases:
        def dispatch(events, request, case, auto_id=None):
            if request is not target:
                _request(events, request, case, auto_id)
                return
            arguments = [auto_id if arg["name"] == "scene_auto_id" else arg["value"] for arg in request["arguments"]]
            compiled = run_compiled_area_callback(compiled_case, arguments)
            events.append({"event": "script_request", "slot": request["slot"], "connection_key": request["connection_key"],
                           "arguments": arguments, "archive_binding_state": request["state"],
                           "fixture_body_entered": compiled["body_entered"], "compiled_callback": compiled})

        replay = _replay(report, projection, CASES[0], dispatch=dispatch)
        result["cases"].append({**replay, "case": compiled_case})
    return {**result, "state": "replayed"}
