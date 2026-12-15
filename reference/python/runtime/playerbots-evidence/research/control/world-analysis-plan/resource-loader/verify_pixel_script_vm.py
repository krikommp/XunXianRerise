"""Verify standalone PixelScript VM execution on archived scripts without native ELFs."""

import argparse
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parent))
from resident_world_clock import LOGIC_STEP_MS
from verify_configured_preload import REFERENCE as ROUTES_REFERENCE
from verify_configured_scenes import PRELOAD_REFERENCE, make_configured_archive
from verify_resource_app import ISOLATED_PYTHON, build_release, check


def verify(source):
    selected = json.loads(ROUTES_REFERENCE.read_bytes())["routes_if_blank_is_zero"]["trade"]["scene_ids_in_table_order"]
    preload = [row for row in json.loads(PRELOAD_REFERENCE.read_bytes())["scenes_in_table_order"]
               if row["scene_id"] in selected]
    with tempfile.TemporaryDirectory(prefix="pixel-script-vm-") as temporary:
        root = Path(temporary)
        archive, release = root / "data.tar.gz", root / "world-resources.pyz"
        count, _, _ = make_configured_archive(source, archive, preload, None, preload_marks=selected)
        package = build_release(release, root / "second.pyz")
        detached = archive.with_suffix(".detached")
        argv = [*ISOLATED_PYTHON, "-X", "utf8", release.name, archive.name, "serve-scenes",
                "--from-config", "--service", "trade", "--configured-preload", "--offline-gameplay", "--offline-clock"]
        with subprocess.Popen(argv, cwd=archive.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              text=True, encoding="utf-8") as process:
            lines = Queue()

            def collect():
                for line in process.stdout:
                    lines.put(json.loads(line))
                lines.put(None)

            def request(op, **fields):
                process.stdin.write(json.dumps({"op": op, **fields}) + "\n")
                process.stdin.flush()
                reply = lines.get(timeout=20)
                check(reply is not None and reply["ok"], f"{op}: {reply}")
                return reply["result"]

            Thread(target=collect, daemon=True).start()
            try:
                startup = lines.get(timeout=240)
                check(startup is not None and startup["state"] == "ready", f"startup failed: {startup}")
                instances = startup["resource_instances"]
                check(len(instances) >= 2, "expected at least two resident trade scenes")
                scene71_id = instances[0]["scene_id"]
                scene167_id = instances[1]["scene_id"]
                archive.rename(detached)
                check(not archive.exists(), "temporary archive could not be detached")

                # 1. c_washi.c on scene 71: timer scheduling, temp slot write 999, table 23 row 481 check & charge/reject
                tick_ms = 0
                request("world-step", tick_ms=tick_ms)

                def advance(steps, *, paused=False):
                    nonlocal tick_ms
                    tick_ms += steps * LOGIC_STEP_MS
                    return request("world-step", tick_ms=tick_ms, paused=paused)["script_vm_timers"]

                def dispatch_at_boundary(delay, timer):
                    remaining = delay - 1
                    while remaining:
                        steps = min(11, remaining)
                        check(advance(steps) == {"pending": 1, "dispatch": []}, f"early dispatch of {timer}")
                        remaining -= steps
                    check(advance(1, paused=True) == {"pending": 1, "dispatch": []},
                          f"paused clock dispatched {timer}")
                    fired = advance(1)
                    check(len(fired["dispatch"]) == 1
                          and all(fired["dispatch"][0][key] == value for key, value in timer.items())
                          and "result" in fired["dispatch"][0], f"expected one successful dispatch: {fired}")
                    return fired["dispatch"][0]["result"]

                washi_init = request("script-vm-exec", script_key="c_washi", function="Scn_Init",
                                     args=[scene71_id, scene71_id], scene_id=scene71_id, queue_timers=True)
                check(washi_init["effects"]["timers"] == [{
                    "module": "c_washi", "function": "SetSubMoneyTempFlag",
                    "delay_steps": 15000, "args": [scene71_id],
                }], f"unexpected c_washi init timer: {washi_init}")

                check(request("scene-temp-word", scene_id=scene71_id, slot=1)["value"] == 0,
                      "washi flag set before dispatch")
                check(washi_init["queued_timers"] == [
                    {"timer_id": 1, "due_step": 15000, "function": "SetSubMoneyTempFlag"},
                ], f"unexpected startup timer: {washi_init}")
                washi_flag = dispatch_at_boundary(15000, washi_init["queued_timers"][0])
                slot1 = request("scene-temp-word", scene_id=scene71_id, slot=1)
                check(washi_flag["effects"]["scene_slots"][str(scene71_id)]["1"] == 999
                      and slot1["value"] == 999, f"slot 1 not set to 999: {washi_flag}")

                washi_in = request("script-vm-exec", script_key="c_washi", function="Scn_PlayerIn",
                                   args=[scene71_id, scene71_id, 1001], scene_id=scene71_id, queue_timers=True,
                                   host_state={"players": {"1001": {"atbs": {"35": 60, "59": 2, "60": 9}}}})
                check(washi_in["effects"]["timers"] == [{
                    "module": "c_washi", "function": "SubMoney",
                    "delay_steps": 25, "args": [scene71_id, 1001],
                }], f"unexpected c_washi Scn_PlayerIn timer: {washi_in}")

                washi_paid = dispatch_at_boundary(25, washi_in["queued_timers"][0])
                check(washi_paid["effects"]["money_ops"] == [{
                    "player_gid": 1001, "delta": -50, "log_type": 1062,
                    "log_sub": 79, "bound_flag": 1, "succeeded": True,
                }] and washi_paid["effects"]["messages"][0]["talk_id"] == 196,
                      f"c_washi SubMoney paid branch failed: {washi_paid}")

                poor_entry = request("script-vm-exec", script_key="c_washi", function="Scn_PlayerIn",
                                     args=[scene71_id, scene71_id, 1002], scene_id=scene71_id, queue_timers=True,
                                     host_state={"players": {"1002": {"atbs": {"35": 10, "59": 2, "60": 9}}}})
                washi_poor = dispatch_at_boundary(25, poor_entry["queued_timers"][0])
                check(washi_poor["effects"]["server_changes"][-1]["target_server_index"] == 2
                      and washi_poor["effects"]["timers"][0] == {
                          "module": "c_washi", "function": "OutPutForbidMsg",
                          "delay_steps": 50, "args": [198, 1002, 50],
                      }, f"c_washi SubMoney kick branch failed: {washi_poor}")
                washi_forbid = dispatch_at_boundary(50, washi_poor["queued_timers"][0])
                check(washi_forbid["effects"]["messages"][0]["talk_id"] == 198
                      and advance(1) == {"pending": 0, "dispatch": []},
                      f"delayed notice missing or repeated: {washi_forbid}")

                # 2. a_zyt_step.c on scene 167: door closed skip, dead teammate guard 5823, live clear/enter floor
                zyt_init = request("zyt-init-tower", scene_id=scene167_id, tower_id=1, player_gids=[2001, 2002])
                check((zyt_init["floor"], zyt_init["last_floor"], zyt_init["door"]) == (1, 18, 0),
                      f"unexpected zyt init: {zyt_init}")
                zyt_closed = request("script-vm-exec", script_key="a_zyt_step", function="Area_PlayerIn",
                                     args=[scene167_id, 1, 2001], scene_id=scene167_id)
                check(not zyt_closed["effects"]["messages"] and not zyt_closed["effects"]["run_scripts"],
                      f"a_zyt_step should return early when door closed: {zyt_closed}")

                request("zyt-record-kill", scene_id=scene167_id, require_kills=2)
                request("zyt-record-kill", scene_id=scene167_id, require_kills=2)
                zyt_blocked = request("script-vm-exec", script_key="a_zyt_step", function="Area_PlayerIn",
                                      args=[scene167_id, 1, 2001], scene_id=scene167_id,
                                      host_state={"players": {
                                          "2001": {"dword_temp": {"120": 2}, "dead": False},
                                          "2002": {"dword_temp": {"120": 0}, "dead": False},
                                      }})
                check(zyt_blocked["effects"]["messages"] == [{
                    "talk_id": 5823, "channel": 0, "send_mode": 31, "target": scene167_id, "args": [],
                }] and not zyt_blocked["effects"]["run_scripts"],
                      f"a_zyt_step failed to block zero-life teammate: {zyt_blocked}")

                zyt_pass = request("script-vm-exec", script_key="a_zyt_step", function="Area_PlayerIn",
                                   args=[scene167_id, 1, 2001], scene_id=scene167_id,
                                   host_state={"players": {
                                       "2001": {"dword_temp": {"120": 2}, "dead": False},
                                       "2002": {"dword_temp": {"120": 1}, "dead": False},
                                   }})
                check(zyt_pass["effects"]["run_scripts"] == [
                    {"script_key": "zyt_floor", "function": "ClearScn", "args": [scene167_id]},
                    {"script_key": "zyt_floor", "function": "EnterFloor", "args": [scene167_id]},
                ], f"a_zyt_step failed to dispatch floor advance scripts: {zyt_pass}")

                # 3. m_duoqi_afterskillaward.c on scene 71: real table 1693/1681, slot 54/55, ResetDuoqi & variant score
                portals = {
                    "fb_duikang_fuhuo01": {"x": 111.5, "z": 222.5, "area_id": 3587},
                    "fb_duikang_fuhuo02": {"x": 333.5, "z": 444.5, "area_id": 3586},
                }
                duoqi_blue = request("script-vm-exec", script_key="m_duoqi_afterskillaward",
                                     function="Skill_Trigger", args=[scene71_id, 0, 0, 3001, 0], scene_id=scene71_id,
                                     host_state={
                                         "temp_slots": {"9": 70},
                                         "portals": portals,
                                         "player_gids": [3001, 3002],
                                         "players": {
                                             "3001": {"name": "BlueHero", "atbs": {"1": 70, "21": 201},
                                                      "area_excel_id": 3581, "states": [40236, 40343]},
                                             "3002": {"name": "YellowHero", "atbs": {"1": 70, "21": 202},
                                                      "area_excel_id": 3586, "states": [40236]},
                                         },
                                     })
                b_eff = duoqi_blue["effects"]
                check(b_eff["scene_slots"][str(scene71_id)]["54"] == 180
                      and b_eff["messages"][0]["talk_id"] == 44048
                      and b_eff["run_scripts"] == [{"script_key": "c_fb_duikang", "function": "AllScnUpdateScore",
                                                    "args": [scene71_id, 180, 0, 0]}]
                      and b_eff["npc_spawns"] == [{"scene_id": scene71_id, "area_excel_id": 3579,
                                                   "cha_id": 12485, "count": 1}]
                      and b_eff["box_clears"] == [{"player_gid": 3001, "box_id": 12}]
                      and b_eff["cha_logs"] == [{"player_gid": 3001, "text": "1552, DQ_Duikang, 3581, 180"}]
                      and {m["player_gid"]: m["area_id"] for m in b_eff["moves"]} == {3001: 3587, 3002: 3586},
                      f"duoqi blue Skill_Trigger mismatch: {b_eff}")

                duoqi_yellow = request("script-vm-exec", script_key="m_duoqi_afterskillaward",
                                       function="Skill_Trigger", args=[scene71_id, 0, 0, 3002, 0], scene_id=scene71_id,
                                       host_state={
                                           "portals": portals,
                                           "player_gids": [3002],
                                           "players": {
                                               "3002": {"name": "YellowHero", "atbs": {"1": 70, "21": 202},
                                                        "area_excel_id": 3586, "states": [40236]},
                                           },
                                       })
                y_eff = duoqi_yellow["effects"]
                slot54 = request("scene-temp-word", scene_id=scene71_id, slot=54)
                slot55 = request("scene-temp-word", scene_id=scene71_id, slot=55)
                variant_scores = y_eff["scene_variants"][str(scene71_id)]["1"]
                check((slot54["value"], slot55["value"]) == (180, 180)
                      and y_eff["messages"][0]["talk_id"] == 44081
                      and y_eff["run_scripts"] == [{"script_key": "c_fb_duikang", "function": "AllScnUpdateScore",
                                                    "args": [scene71_id, 180, 180, 0]}]
                      and variant_scores["3001"]["1"] == 180 and variant_scores["3002"]["1"] == 180,
                      f"duoqi yellow Skill_Trigger mismatch: {y_eff}")

                # 4. casualcopy_script/master/n_fb_master_getitem.c: NPC dialogue (table 1021 row 1984) & item grant
                master_host = {
                    "npcs": {"9001": {"scene_id": scene167_id, "atbs": {"0": 1984}}},
                    "players": {"4001": {"scene_id": scene167_id, "dword_temp": {"146": 0}}},
                }
                dlg_talk = request("script-vm-exec", script_key="n_fb_master_getitem",
                                   function="Npc_Talk", args=[scene167_id, 9001, 4001],
                                   scene_id=scene167_id, host_state=master_host)
                check(dlg_talk["effects"]["dialogs"] == [{
                    "talk_id": 5647, "npc_id": 9001,
                    "selections": [
                        {"button_talk_id": 5648, "arg": 5, "callback": "Accept"},
                        {"button_talk_id": 5649, "arg": 7, "callback": "Accept"},
                        {"button_talk_id": 5650, "arg": 9, "callback": "Accept"},
                    ],
                    "closed_for_player": 4001, "flag": 0,
                }], f"n_fb_master_getitem Npc_Talk mismatch: {dlg_talk}")

                dlg_accept = request("script-vm-exec", script_key="n_fb_master_getitem",
                                     function="Accept", args=[5, scene167_id, 9001, 4001],
                                     scene_id=scene167_id, host_state=master_host)
                check(dlg_accept["effects"]["item_adds"] == [{"player_gid": 4001, "item_id": 7779, "count": 1, "log_type": 1}]
                      and dlg_accept["effects"]["player_temp_writes"] == [{"player_gid": 4001, "slot": 146, "value": 1, "width": 32}]
                      and dlg_accept["effects"]["dialogs"] == [{"action": "end_talk", "player_gid": 4001}],
                      f"n_fb_master_getitem Accept mismatch: {dlg_accept}")

                request("shutdown")
                check(process.wait(timeout=20) == 0, "pixel script vm session shutdown failed")
            finally:
                if process.poll() is None:
                    process.kill()
                if detached.exists():
                    detached.rename(archive)
    return {
        "scope": "offline_pixel_script_vm",
        "passed": True,
        "input_members": count,
        "release": package,
        "washi": {"init": washi_init, "flag": washi_flag, "paid": washi_paid, "poor": washi_poor,
                  "delayed_notice": washi_forbid},
        "zhenyaota": {"closed": zyt_closed, "blocked": zyt_blocked, "passed": zyt_pass},
        "duoqi": {"blue": duoqi_blue, "yellow": duoqi_yellow},
        "master_getitem": {"talk": dlg_talk, "accept": dlg_accept},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(verify(parser.parse_args().archive), ensure_ascii=False, indent=2))
