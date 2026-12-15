"""Read the archived delayed entry guards and replay them with local objects."""

import math
import re
from dataclasses import dataclass

from scene_timer_state_fixture import FixtureScene
from source_lex import mask_comments
from startup_scene_timer import _INITIAL_TICK_MS, _LOGIC_STEP_MS, _TimerQueue, timer_fixture_instance
from startup_scripts import _make_request
from table_loader import AmbiguousRow, MissingRow


_ENTRY = re.compile(
    r'\s*void\s+Scn_PlayerIn\(\s*int\s+(?P<scene>\w+)\s*,\s*int\s+\w+\s*,\s*int\s+(?P<player>\w+)\s*\)\s*\{'
    r'\s*(?P<call>G_AddTimerFunc2)\s*\(\s*NULL\s*,\s*"(?P<function>[A-Za-z_]\w*)"\s*,\s*'
    r'(?P<delay>[0-9]+(?:[ \t]*\*[ \t]*[0-9]+)*)\s*,\s*(?P=scene)\s*,\s*(?P=player)\s*\)\s*;\s*\}'
)
_GUARDS = (
    r"void\s+{function}\s*\(\s*int\s+(?P<scene>\w+)\s*,\s*int\s+(?P<player>\w+)\s*\)\s*\{{"
    r"\s*UtilityData\s+(?P<helper>\w+)\s*;\s*"
    r"if\s*\(\s*!\s*(?P=helper)\.CheckScn\s*\(\s*(?P=scene)\s*\)\s*\)\s*return\s*;\s*"
    r"if\s*\(\s*!\s*(?P=helper)\.TryPlayerGID\s*\(\s*(?P=player)\s*\)\s*\)\s*return\s*;\s*"
    r"if\s*\(\s*!\s*(?P=helper)\.CheckLine\s*\(\s*define\s*,\s*(?P<key>\w+)\s*\)\s*\)\s*return\s*;"
    r"\s*CScnUnitS\s*\*\s*(?P<unit>\w+)\s*=\s*(?P=helper)\.GetScnUnit\s*\(\s*\)\s*;"
    r"\s*CPlayerDataMngS\s*\*\s*\w+\s*=\s*(?P=helper)\.GetPlayerMng\s*\(\s*\)\s*;"
    r"\s*SExcelLine\s*\*\s*\w+\s*=\s*(?P=helper)\.GetLine\s*\(\s*\)\s*;"
    r"\s*if\s*\(\s*(?P<read>(?P=unit)->GetDWordTemp)\s*\(\s*{slot}\s*\)\s*!=\s*{value}\s*\)\s*return\s*;"
)


def scene_player_entry_input(tables, scripts, sources, state_input):
    if state_input["state"] != "resolved":
        return {"state": state_input["state"]}
    registrations = tables.manager.tables.get(149)
    if registrations is None or not registrations.members:
        return {"state": "registration_unavailable"}
    try:
        resolve = _make_request(registrations, scripts, sources, (26,), include_metadata=True)
    except (ValueError, IndexError):
        return {"state": "registration_unavailable"}
    request = resolve("c_washi", 26)
    if request["state"] != "static_candidate":
        return {"state": "entry_request_unverified"}
    evidence, = request["sources"]
    definition, = evidence["matching_definitions"]
    path = definition["path"]
    if path != state_input["source_path"]:
        return {"state": "script_source_mismatch"}
    lines = mask_comments(scripts[path].text).splitlines(keepends=True)
    index = definition["line"] - 1
    match = _ENTRY.match("".join(lines[index:]))
    if match is None:
        return {"state": "entry_timer_unverified"}
    steps = math.prod(int(token) for token in match["delay"].split("*"))
    if not 0 < steps * _LOGIC_STEP_MS < 2**31:
        return {"state": "entry_delay_outside_verified_range"}
    fields = state_input["constants"]
    function = match["function"]
    guard = re.search(_GUARDS.format(function=re.escape(function), slot=re.escape(fields["slot"]["name"]),
                                    value=re.escape(fields["value"]["name"])), "".join(lines[index:]))
    if guard is None:
        return {"state": "callback_guards_unverified"}
    key_pattern = re.compile(r"\s*#\s*define\s+" + re.escape(guard["key"]) + r"[ \t]+([0-9]+)\s*")
    keys = [(line, int(token[1])) for line, text in enumerate(lines, 1) if (token := key_pattern.fullmatch(text))]
    if len(keys) != 1:
        return {"state": "definition_key_unverified"}
    key_line, key = keys[0]
    table = tables.manager.tables.get(23)
    if table is None or not table.members or tables.missing_members.get(23):
        return {"state": "definition_table_unavailable"}
    try:
        row = table.row(key)
    except (AmbiguousRow, MissingRow):
        return {"state": "definition_row_unverified"}
    return {"state": "resolved", "entry": request, "entry_line": definition["line"],
            "timer_line": index + match.string.count("\n", 0, match.start("call")) + 1,
            "target_module": "c_washi", "target_declaration": f"void {function}(int,int)",
            "delay_expression": match["delay"], "delay_steps": steps,
            "definition": {"table_id": 23, "row_key": key, "constant_line": key_line,
                           "path": row.path, "line": row.line},
            "flag_read_line": index + guard.string.count("\n", 0, guard.start("read")) + 1}


@dataclass
class FixturePlayer:
    scene_auto_id: int | None
    loaded: bool = True
    role_available: bool = True


def _read_entry_guards(scene_index, player_index, scene_id, player_gid, definition_exists, slot, expected):
    scene = scene_index.get(scene_id)
    if scene is None or not scene.has_object_manager:
        return {"state": "scene_unavailable"}
    player = player_index.get(player_gid)
    if player is None or not player.loaded:
        return {"state": "player_unavailable"}
    if player.scene_auto_id is None or not player.role_available:
        return {"state": "player_role_unavailable"}
    if not definition_exists:
        return {"state": "definition_missing"}
    # The real read can allocate the array even if the comparison fails.
    if scene.words is None:
        scene.words = [0] * 100
    flag = scene.word(slot)
    return {"state": "guards_passed" if flag == expected else "flag_not_enabled", "flag_read": flag,
            "entry_scene_auto_id": scene_id, "player_scene_auto_id": player.scene_auto_id}


def scene_player_entry_fixture(report):
    source = report.get("scene_player_entry_input", {"state": "script_requests_unavailable"})
    result = {"scope": "synthetic_scene_player_entry_guards", "state": source["state"], "cases": []}
    if source["state"] != "resolved":
        return result
    write = report["scene_timer_input"]
    state = report["scene_timer_state_input"]
    instance = timer_fixture_instance(report, write)
    if instance is None:
        return {**result, "state": "fixture_instance_unavailable"}
    slot, value = (state["constants"][name]["value"] for name in ("slot", "value"))
    gid = 7001
    for name in ("ready", "before_flag_write", "same_due_tick", "scene_removed", "player_removed",
                 "player_unloaded", "role_missing", "definition_missing", "player_changed_scene"):
        queue = _TimerQueue(_LOGIC_STEP_MS)
        scene = FixtureScene(instance, 71, True)
        player = FixturePlayer(instance)
        scenes, players = {instance: scene}, {gid: player}
        writer = queue.add(_INITIAL_TICK_MS, write["delay_steps"], write["target_module"], write["target_declaration"],
                           (instance,), queue_accepts=True)
        due = writer["due_tick"]
        trace = []

        def set_flag(auto_id):
            target = scenes.get(auto_id)
            if target is not None and target.has_object_manager:
                target.set_word(slot, value)

        def read_flag(auto_id, player_gid):
            trace.append(_read_entry_guards(scenes, players, auto_id, player_gid, name != "definition_missing", slot, value))

        def resolve(module, declaration):
            return "called", set_flag if declaration == write["target_declaration"] else read_flag

        entry_delay = source["delay_steps"] * _LOGIC_STEP_MS
        arrival = _INITIAL_TICK_MS if name == "before_flag_write" else due + 1
        if name == "same_due_tick":
            arrival = due - entry_delay
        previous = queue.poll(arrival, resolve)
        reader = queue.add(arrival, source["delay_steps"], source["target_module"], source["target_declaration"],
                           (instance, gid), queue_accepts=True)
        if name == "scene_removed":
            del scenes[instance]
        elif name == "player_removed":
            del players[gid]
        elif name == "player_unloaded":
            player.loaded = False
        elif name == "role_missing":
            player.role_available = False
        elif name == "player_changed_scene":
            player.scene_auto_id = instance + 1
            scenes[instance + 1] = FixtureScene(instance + 1, 72, True)
        polls = [{"tick": tick, "dispatch": queue.poll(tick, resolve)}
                 for tick in (reader["due_tick"] - 1, reader["due_tick"], reader["due_tick"] + 1)]
        result["cases"].append({"case": name, "entry_arguments": [instance, 71, gid], "writer_dispatch_before_entry": previous,
                                "submission": reader, "polls": polls, "guards": trace})
    return {**result, "state": "replayed", "fixture_scene_auto_id": instance, "fixture_player_gid": gid}
