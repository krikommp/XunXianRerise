"""Verify the archived scene 133 tutorial entry and its first delayed callback."""

import argparse
import json
from pathlib import Path

from configured_world import open_configured_world
from pixel_script_vm import WorldScriptHost, execute_script
from resident_world_clock import LOGIC_STEP_MS
from verify_resource_app import check
from world_data import TableSet


def verify(archive):
    mount, _ = open_configured_world(archive, ("mb", "script"), service="world")
    with mount as resources:
        tables = TableSet.load(resources, "mb", (123, 149)).manager
        scene = tables.table(123).row(133)
        script = tables.table(149).row(231)
        key = f"c_{scene.cells[31]}"
        check(key == script.cells[2] == "c_noviceteaching", "scene 133 tutorial registration mismatch")
        paths = [name for name in resources.names("script") if Path(name).stem == key and name.endswith(".c")]
        check(len(paths) == 1, "expected a unique registered tutorial source")
        path, = paths
        instance, player_id = 1, 90001
        flags = {}
        fps = 1000 // LOGIC_STEP_MS
        player = {"scene_id": instance, "dword_flags": flags, "x": 660.0, "z": 463.0}
        teacher = {"scene_id": instance, "alias": "noviceteaching_teacher1", "x": 660.0, "z": 470.0}

        def run(function, args):
            host = WorldScriptHost(
                tables, scenes={instance: {"scene_excel_id": 133}},
                players={player_id: player}, npcs={1: teacher},
                current_script_key=key, current_script_id=231,
                constants={"g_iLogicFPS": fps},
            )
            return execute_script(resources, path, function, args, host=host)["effects"]

        enter = run("Scn_PlayerIn", [instance, 133, player_id])
        check(enter["ui_packets"] == [{"player_gid": player_id, "cmd": 0xDA, "args": [1113, 0, 0]}],
              "entry must request movie 1113")
        check(enter["timers"] == [{"module": key, "function": "Scn_PlayerIn_Start",
                                  "delay_steps": fps * 5, "args": [instance, 133, player_id]}],
              "entry must schedule the tutorial callback after five seconds")
        timer, = enter["timers"]
        tutorial = run(timer["function"], timer["args"])
        check(tutorial["ui_packets"] == [{"player_gid": player_id, "cmd": 50, "args": [0, 0, 0]}],
              "delayed entry must open the tutorial UI")
        check([message["talk_id"] for message in tutorial["messages"]] == [5100],
              "delayed entry must produce welcome text 5100")
        check(flags == {55: 1} and tutorial["player_flag_writes"] ==
              [{"player_gid": player_id, "slot": 55, "value": 1}], "tutorial must enter the movement step")
        check(tutorial["timers"] == [{"module": key, "function": "TeachStart",
                                     "delay_steps": 10, "args": [instance, player_id]}],
              "delayed entry must schedule the next tutorial step")
        teach, = tutorial["timers"]
        movement = run(teach["function"], teach["args"])
        check(movement["ui_packets"] == [{"player_gid": player_id, "cmd": 50, "args": [1, 0, 0]}]
              and movement["timers"] == [{"module": key, "function": "CheckMove", "delay_steps": fps,
                                          "args": [instance, player_id, 1, 1]}],
              "movement tutorial must keep polling while the player is away from the teacher")
        approaching, = movement["timers"]
        player["z"] = 469.0
        direct = run(approaching["function"], approaching["args"])
        check(direct["ui_packets"] == [{"player_gid": player_id, "cmd": 50, "args": [2, 0, 0]}]
              and flags == {55: 2} and not direct["timers"],
              "approaching the teacher must open the direct-quest prompt and finish polling")
        return {"passed": True, "scope": "archived_tutorial_entry_callbacks", "scene_id": 133,
                "registration_line": script.line, "source": path, "entry": enter, "tutorial": tutorial,
                "movement": movement, "direct_quest_prompt": direct}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    print(json.dumps(verify(args.archive), ensure_ascii=False, indent=2))
