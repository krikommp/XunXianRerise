"""Local career selection for the single-user Buzhoushan practice gateway."""

from copy import deepcopy
import json
import os
import time

from player_save_codec import (
    decode_player_save, read_player_attributes, read_player_items, read_player_skills,
    read_player_shortcut_properties,
)
from starter_inventory import starter_inventory_plan


def training_weapon(career):
    # Table 41, class 2, level 100. The starter axe cannot generate rage
    # against a training dummy at the level-100 damage threshold.
    return 59729 if career in (1, 2) else None


class TrainingRoster:
    def __init__(self, directory, status, scene, saves):
        self.request = status.with_name("switch.json")
        self.result = {"pid": os.getpid(), "request": None, "stage": 0, "boost": 0, "boss_mode": True}
        self.run = None
        self.roles = {}
        self.objects = deepcopy(scene.refresh_objects)
        self.targets = deepcopy(scene.trial_combat.crystals)
        slots = directory / "method-slots.json"
        if slots.is_file():
            from read_table import typed_value
            from trial_combat import GROUP_TABLE
            manager = scene.trial_combat.manager
            scene.client_method_slots = {}
            for key, source, method, destination in json.loads(slots.read_bytes()):
                ids = typed_value(manager.table(GROUP_TABLE[key // 1000]).row(key).cells[2], 4)
                if not (0 < source < len(ids) and ids[source] == method and 0 <= destination < 128):
                    raise ValueError(f"incompatible method mapping for {key}/{source}")
                scene.client_method_slots[key, source] = destination
        for career in range(1, 11):
            path = directory / str(career) / "saves" / "90001.v11.bin"
            if saves.resolve() == path.parent.resolve():
                raise ValueError("training templates require a separate session directory")
            blob = path.read_bytes()
            self.validate(blob, career, scene.starter_tables)
            self.roles[career] = blob
        active = (saves / "90001.v11.bin").read_bytes()
        career = read_player_attributes(active)[42]
        if self.roles.get(career) != active:
            raise ValueError("training must start from a fresh career template")
        self.result["career"] = career

    @staticmethod
    def validate(blob, career, tables):
        info = decode_player_save(blob)
        attrs = read_player_attributes(blob)
        if (info["identity"] != {"only_id": 90001, "account_id": 7001}
                or info["safe_fields"]["scene_id"] != 133 or attrs.get(42) != career
                or attrs.get(1) != 100 or attrs.get(0) != 57):
            raise ValueError(f"incorrect training template for career {career}")
        plan = starter_inventory_plan(tables, 57, career, weapon=training_weapon(career))
        equipped = {i["position_code"]: i["template_id"] for i in read_player_items(blob).values()}
        learned = read_player_skills(blob)
        kinds, actions = (read_player_shortcut_properties(blob)[i] for i in (22, 23))
        if (any(equipped.get(g["final_position"]) != g["template_id"] for g in plan["grants"])
                or not {15, 42} <= learned.keys()
                or any(actions.get(i) not in learned for i, k in kinds.items() if k == 2)):
            raise ValueError(f"incorrect gear or bindings for career {career}")

    def poll(self, server):
        if self.run is not None:
            with server._lock:
                self.result["stage"] = self.run.stage
                targets = server.world_scene.trial_combat.crystals
                progress = self.run.progress(targets, time.monotonic())
                self.result["progress"] = progress
                self.result["cleared"] = progress["phase"] == "cleared"
                self.result["conditions"] = self.run.conditions(targets) if self.run.actor in targets else None
        if not self.request.is_file():
            return self.result
        try:
            data = json.loads(self.request.read_bytes())
        except (ValueError, OSError):
            return self.result
        if not isinstance(data, dict):
            return self.result
        token, career = data.get("request"), data.get("career")
        if not isinstance(token, str) or len(token) != 32 or token == self.result["request"]:
            return self.result
        self.result.update(request=token, error=None)
        if type(career) is not int or career not in self.roles:
            self.result["error"] = "invalid career"
            return self.result
        stage, boost = data.get("stage", 0), data.get("boost", 0)
        if type(stage) is not int or type(boost) is not int or (not stage and boost):
            self.result["error"] = "invalid challenge options"
            return self.result
        try:
            objects, targets = deepcopy(self.objects), deepcopy(self.targets)
            blob = self.roles[career]
            run = None
            if stage:
                from boss_practice import BossRun, boost_role
                blob = boost_role(blob, boost, stage)
                run = BossRun.prepare(server.world_scene.trial_combat, objects, targets, stage, boost)
                server.restart_training(blob, objects, targets, boss_run=run)
            else:
                server.restart_training(blob, objects, targets)
        except (LookupError, OSError, ValueError) as exc:
            self.result["error"] = str(exc)
        else:
            self.run = run
            self.result.update(career=career, stage=stage, boost=boost, cleared=False,
                               progress=run.progress(targets, time.monotonic()) if run else None,
                               conditions=run.conditions(targets) if run else None)
        return self.result
