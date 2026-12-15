"""Run the resident novice scene script against a gateway-owned player."""

from collections import deque
from dataclasses import dataclass, field, replace
import heapq
import math
import secrets
import struct

from gateway_world_entry import (
    PLAYER_ATTRIBUTE_TABLE, encode_player_attribute, encode_player_dword_flag, encode_quest_added,
    encode_quest_status, encode_scene_text, encode_scene_ui,
)
from pixel_script_vm import PixelScriptError, PixelScriptVM, WorldScriptHost, parse_pixel_script, preprocess_script
from item_use_runtime import GiftInventory
from player_save_codec import (
    append_player_quest_unit, read_player_attributes, read_player_dword_flags, read_player_quest_status,
    read_player_quest_units, read_player_inventory, remove_player_quest_unit,
    update_player_attribute, update_player_dword_flags, update_player_quest_status,
)
from resident_world_clock import LOGIC_STEP_MS
from startup_scripts import TABLE_ID, _make_request


PLAYER_DWORD_FLAG_TABLE = 146
QUEST_TABLE = 102
WELCOME_QUEST = 2400
TRIAL_QUEST = 2401
EXPERIENCE_ATTRIBUTE = 41
TUTORIAL_STEP = 55
BOUND_MONEY_ATTRIBUTE = 75


@dataclass
class SceneScriptState:
    flags: dict
    timers: list = field(default_factory=list)
    packets: deque = field(default_factory=deque)
    callbacks: int = 0
    error: str | None = None
    direct_quest_requested: bool = False
    trial_quest_requested: bool = False
    trial_completion_requested: bool = False


class NoviceSceneScript:
    def __init__(self, world, construction, objects, key, registration, path):
        self.world = world
        self.key = key
        self.registration = registration
        self.instance = construction["instance_id"]
        self.scene_id = construction["scene_id"]
        self.program = parse_pixel_script(preprocess_script(world.scripts, path)["source"])
        flag_table = world.main.manager.table(PLAYER_DWORD_FLAG_TABLE)
        self.client_flag_slots = {
            key for key, row in flag_table.by_key.items()
            if key not in flag_table.ambiguous and len(row.cells) > 2 and int(row.cells[2].strip() or "0")
        }
        self.npcs = {
            nid: {"scene_id": self.instance, "alias": obj["alias"], "x": obj["position_xz"][0],
                  "z": obj["position_xz"][1]}
            for nid, obj in objects.objects.items() if obj["kind"] == "npc"
        }
        self.teacher_id = next(nid for nid, obj in objects.objects.items()
                               if obj["kind"] == "npc" and obj["alias"] == "noviceteaching_teacher1"
                               and obj["template_id"] == 7000)
        quests = world.main.manager.table(QUEST_TABLE)
        quest = quests.row(WELCOME_QUEST)
        if (quest.cells[3] != "4" or any(quest.cells[5:7]) or quest.cells[7:9] != ("3", "291")
                or any(quest.cells[11:78]) or int(quest.cells[78]) <= 0):
            raise ValueError("welcome quest uses unsupported requirements or rewards")
        self.bound_money_award = int(quest.cells[78])
        self.level_floor, self.level_ceiling = (int(value or "0") for value in quest.cells[9:11])
        self.bound_money_limit = int(world.main.manager.table(PLAYER_ATTRIBUTE_TABLE)
                                     .row(BOUND_MONEY_ATTRIBUTE).cells[5])
        trial = quests.row(TRIAL_QUEST)
        if (trial.cells[5:7] != ("3", "291") or trial.cells[11:15] != ("5", "2400", "1", "1")
                or any(trial.cells[15:39])):
            raise ValueError("trial quest uses unsupported acceptance requirements")
        self.trial_level_floor, self.trial_level_ceiling = (int(value or "0") for value in trial.cells[9:11])
        script_table = world.main.manager.table(TABLE_ID)
        self.trial_item = int(trial.cells[40] or "0")
        self.trial_experience = int(trial.cells[75] or "0")
        request = _make_request(script_table, world.scripts, world.script_sources, (20, 21))
        self.quest_callbacks = {}
        for quest_id, row, slot in ((WELCOME_QUEST, quest, 20), (TRIAL_QUEST, trial, 21)):
            script_id = int(row.cells[80])
            script_key = script_table.row(script_id).cells[2]
            binding = request(script_key, slot)
            if binding["state"] != "static_candidate":
                raise ValueError(f"quest {quest_id} cannot bind slot {slot}: {binding['state']}")
            program = parse_pixel_script(preprocess_script(world.scripts, binding["sources"][0]["path"])["source"])
            self.quest_callbacks[quest_id] = (script_key, script_id, int(row.cells[81] or "0"), program)
        if request(self.quest_callbacks[TRIAL_QUEST][0], 20)["state"] != "static_candidate":
            raise ValueError("novice trial completion callback is missing")

    def enter(self, now, player_id, save):
        state = SceneScriptState(read_player_dword_flags(save))
        heapq.heappush(state.timers, (now, "Scn_PlayerIn", (self.instance, self.scene_id, player_id)))
        return state

    def poll(self, now, state, player_id, position):
        if state.packets or not state.timers or state.timers[0][0] > now:
            return
        _, function, args = heapq.heappop(state.timers)
        self._run(now, state, player_id, position, function, args)

    def near_teacher(self, position):
        teacher = self.npcs[self.teacher_id]
        return math.hypot(position[0] - teacher["x"], position[2] - teacher["z"]) <= 3

    def complete_welcome_quest(self, now, state, player_id, position, save):
        if read_player_quest_status(save, WELCOME_QUEST) != 0 or not self.near_teacher(position):
            return None
        attributes = read_player_attributes(save)
        level = attributes.get(1, 0)
        if level < self.level_floor or (self.level_ceiling and level > self.level_ceiling):
            return None
        balance = attributes.get(BOUND_MONEY_ATTRIBUTE, 0) + self.bound_money_award
        if not 0 <= balance <= self.bound_money_limit:
            raise ValueError("welcome quest award exceeds the bound-money limit")
        completed = replace(state, flags=state.flags.copy(), timers=state.timers.copy(), packets=deque(state.packets))
        completed.packets.extend((
            encode_player_attribute(BOUND_MONEY_ATTRIBUTE, balance),
            encode_scene_text(4220, self.bound_money_award, message_type=3),
            encode_scene_ui(1, (WELCOME_QUEST, 7, 0)),
            encode_quest_status(WELCOME_QUEST, 1),
        ))
        self._run_quest(now, completed, player_id, position, WELCOME_QUEST, "Quest_Complete")
        if completed.error is not None:
            raise ValueError(completed.error)
        save = update_player_quest_status(save, WELCOME_QUEST, 1)
        save = update_player_attribute(save, BOUND_MONEY_ATTRIBUTE, balance)
        save = update_player_dword_flags(save, completed.flags)
        return completed, save

    def accept_trial_quest(self, now, state, player_id, position, save):
        if (state.flags.get(TUTORIAL_STEP) not in (3, 4) or not self.near_teacher(position)
                or read_player_quest_status(save, WELCOME_QUEST) != 1
                or read_player_quest_status(save, TRIAL_QUEST) != 0):
            return None
        level = read_player_attributes(save).get(1, 0)
        if level < self.trial_level_floor or (self.trial_level_ceiling and level > self.trial_level_ceiling):
            return None
        units = read_player_quest_units(save)
        if TRIAL_QUEST in units:
            return None
        existing_ids = {0, *(unit[3] for unit in units.values())}
        only_id = secrets.randbits(64)
        while only_id in existing_ids:
            only_id = secrets.randbits(64)
        timeout = 0
        accepted = replace(state, flags=state.flags.copy(), timers=state.timers.copy(), packets=deque(state.packets))
        accepted.packets.extend((
            encode_quest_added(TRIAL_QUEST, timeout),
            encode_scene_ui(1, (TRIAL_QUEST, 6, 0)),
            encode_quest_status(TRIAL_QUEST, 2),
        ))
        self._run_quest(now, accepted, player_id, position, TRIAL_QUEST, "Quest_Add")
        if accepted.error is not None:
            raise ValueError(accepted.error)
        save = append_player_quest_unit(save, TRIAL_QUEST, only_id, timeout)
        save = update_player_quest_status(save, TRIAL_QUEST, 2)
        save = update_player_dword_flags(save, accepted.flags)
        return accepted, save

    def complete_trial_quest(self, now, state, player_id, position, save):
        if read_player_quest_status(save, TRIAL_QUEST) != 2 or not self.near_teacher(position):
            return None
        unit = read_player_quest_units(save).get(TRIAL_QUEST)
        if unit is None or unit[5] < 1:
            return None
        units, capacities = read_player_inventory(save)
        inventory = GiftInventory(self.world.main.manager, units, capacities, now // 1000)
        if not inventory.remove_template(self.trial_item, 1, 3):
            return None
        experience = read_player_attributes(save).get(EXPERIENCE_ATTRIBUTE, 0) + self.trial_experience
        completed = replace(state, flags=state.flags.copy(), timers=state.timers.copy(), packets=deque(state.packets))
        completed.packets.append(encode_quest_added(TRIAL_QUEST, 255))
        completed.packets.extend(inventory.packets)
        completed.packets.extend((
            struct.pack("<BBBHHB", 0x71, 0xCC, 5, self.trial_item, 1, 3),
            encode_player_attribute(EXPERIENCE_ATTRIBUTE, experience),
            encode_scene_ui(1, (TRIAL_QUEST, 7, 0)),
            encode_quest_status(TRIAL_QUEST, 1),
        ))
        self._run_quest(now, completed, player_id, position, TRIAL_QUEST, "Quest_Complete")
        if completed.error is not None:
            raise ValueError(completed.error)
        save = inventory.save(save)
        save = remove_player_quest_unit(save, TRIAL_QUEST)
        save = update_player_quest_status(save, TRIAL_QUEST, 1)
        save = update_player_attribute(save, EXPERIENCE_ATTRIBUTE, experience)
        save = update_player_dword_flags(save, completed.flags)
        return completed, save

    def _run_quest(self, now, state, player_id, position, quest_id, function):
        binding = self.quest_callbacks[quest_id]
        args = (self.instance, self.teacher_id, player_id, quest_id, binding[2])
        self._run(now, state, player_id, position, function, args, quest_callback=binding)

    def _run(self, now, state, player_id, position, function, args, *, quest_callback=None):
        flags = state.flags.copy()
        host = WorldScriptHost(
            self.world.main.manager,
            dynamic_tables=self.world.dynamic.manager,
            scenes={self.instance: {"scene_excel_id": self.scene_id}},
            players={player_id: {"scene_id": self.instance, "x": position[0], "z": position[2],
                                 "dword_flags": flags}},
            npcs=self.npcs,
            current_script_key=self.key,
            current_script_id=self.registration,
            constants={"g_iLogicFPS": 1000 // LOGIC_STEP_MS},
        )
        try:
            if quest_callback is not None:
                host.current_script_key, host.current_script_id, _, program = quest_callback
                PixelScriptVM(program, host=host).call(function, *args)
                callback, = host.run_scripts
                if callback["script_key"] != self.key or callback["function"] != "InputStep":
                    raise ValueError("unsupported novice quest continuation")
                function, args = callback["function"], callback["args"]
                host.current_script_key = self.key
                host.current_script_id = self.registration
            PixelScriptVM(self.program, host=host).call(function, *args)
            packets = []
            for kind, event in host.outbound:
                if kind == "text":
                    if event["target"] != player_id or event["send_mode"] != 11 or event["args"]:
                        raise ValueError("unsupported scene script text message")
                    packets.append(encode_scene_text(event["talk_id"], event["channel"]))
                else:
                    if event["player_gid"] != player_id:
                        raise ValueError("scene script recipient differs from its owning player")
                    if kind == "ui":
                        packets.append(encode_scene_ui(event["cmd"], event["args"]))
                    elif event["slot"] in self.client_flag_slots:
                        packets.append(encode_player_dword_flag(event["slot"], event["value"]))
            timers = []
            for timer in host.timers:
                if timer["module"] != self.key or timer["delay_steps"] <= 0:
                    raise ValueError("unsupported scene script timer")
                due = now + timer["delay_steps"] * LOGIC_STEP_MS
                timers.append((due, timer["function"], tuple(timer["args"])))
        except (AttributeError, KeyError, PixelScriptError, TypeError, ValueError) as exc:
            state.error = f"{function}: {exc}"
            state.timers.clear()
            return
        state.flags = flags
        state.packets.extend(packets)
        for timer in timers:
            heapq.heappush(state.timers, timer)
        state.callbacks += 1


def bind_novice_scene_script(world, construction, objects):
    key = (construction["scene_script_request"] or {}).get("connection_key")
    if key != "c_noviceteaching":
        return None
    request = _make_request(world.main.manager.table(TABLE_ID), world.scripts, world.script_sources, (26,))
    binding = request(key, 26)
    if binding["state"] != "static_candidate":
        raise ValueError(f"novice scene entry cannot bind script slot 26: {binding['state']}")
    return NoviceSceneScript(world, construction, objects, key, binding["selected_registration"]["row_key"],
                            binding["sources"][0]["path"])
