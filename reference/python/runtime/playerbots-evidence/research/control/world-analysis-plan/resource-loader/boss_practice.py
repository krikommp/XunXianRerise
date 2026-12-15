"""Opt-in, single-player boss practice for the local scene 133 roster."""

from collections import deque
from dataclasses import dataclass
import math


# The launcher and the gateway use template IDs so the same name can occur twice.
BOSSES = (
    (25870, "仙府长老"), (14619, "如意洞蜈蚣统领"), (12310, "猎苑披甲山猪王"),
    (4503, "谛听"), (14697, "千手圣君"), (14693, "蝗虫大头领"),
    (14575, "暴怒的蜘蛛统领"), (6332, "邪恶金刚"), (21027, "重锤龟将"),
    (2918, "九幽灵蝎"), (4240, "十方幻象"), (4244, "十方幻象"),
    (25636, "青鳍大王"), (25635, "黑夜血狼"),
)
BOOSTS = (("原属性", 0, 0), ("强化", 5000, 100000), ("强力", 25000, 300000),
          ("速测", 160000, 2000000), ("随关强化", 5000, 2000000))
AUTO = len(BOOSTS) - 1


def power_at(tier, stage):
    if tier != AUTO:
        return BOOSTS[tier][1]
    for through, power in ((1, 5000), (4, 12000), (8, 45000), (12, 90000), (len(BOSSES), 480000)):
        if stage <= through:
            return power
    raise ValueError("未知的挑战关卡")


def health_at(tier, stage):
    # Leave a buffer for follow-up hits after a percentage loss in late rounds.
    return 6_000_000 if tier == AUTO and stage >= 13 else BOOSTS[tier][2]


def boost_role(blob, tier, stage=1):
    from player_save_codec import read_player_attributes, update_player_attributes
    if type(tier) is not int or not 0 <= tier < len(BOOSTS):
        raise ValueError("未知的挑战属性档位")
    if not tier:
        return blob
    health = health_at(tier, stage)
    power = power_at(tier, stage)
    attrs = read_player_attributes(blob)
    # Strength, constitution, and spirit. Preserve the career's resource type.
    updates = {3: attrs[3] + power, 4: attrs[4] + health // 10,
               5: attrs[5] + power, 7: attrs[7] + health}
    if attrs[33] != 2 and attrs[42] != 10:
        updates[8] = attrs.get(8, 0) + power * 10
    return update_player_attributes(blob, updates)


@dataclass
class BossRun:
    waiting: deque
    actor: int
    stage: int
    boost: int

    @classmethod
    def prepare(cls, combat, objects, targets, start, tier):
        if type(start) is not int or not 1 <= start <= len(BOSSES):
            raise ValueError("未知的挑战关卡")
        # Borrow the resolved ground and navigation of the isolated dummy.
        anchor, = (o for o in objects.values() if o.get("training_dummy") and o["npc_name"] == "练功木桩")
        for key, obj in tuple(objects.items()):
            if obj.get("training_dummy") or obj.get("practice_sentry"):
                del objects[key]
                targets.pop(key, None)
        waiting = deque()
        for stage, (template, name) in enumerate(BOSSES[start-1:], start):
            npc = combat.manager.table(82).row(template).cells
            fight = combat.manager.table(88).row(int(npc[4])).cells
            if npc[0] != name or not 0 < int(fight[24]):
                raise ValueError(f"首领模板不匹配 {template}")
            obj = dict(object_id=0, kind="npc", template_id=template, appearance_id=int(npc[5]),
                       npc_name=f"[{stage}/{len(BOSSES)}]{name}", npc_level=int(fight[1]),
                       position_xz=anchor["position_xz"], ground_height=anchor["ground_height"],
                       navigation_id=anchor["navigation_id"], portal_yaw=anchor["portal_yaw"],
                       area_id=anchor["area_id"], refresh={}, practice_boss=stage)
            target = combat.create_target(0, obj)
            target.loot_seconds = 30
            waiting.append((obj, target))
        actor = max(objects, default=0) + 1
        if actor + len(waiting) >= 65535:
            raise ValueError("挑战场景对象编号不足")
        run = cls(waiting, actor, start, tier)
        run.spawn(objects, targets, actor)
        return run

    def spawn(self, objects, targets, actor):
        obj, target = self.waiting.popleft()
        self.actor = obj["object_id"] = target.object_id = actor
        self.stage = obj["practice_boss"]
        objects[actor] = obj
        targets[actor] = target

    def round_attributes(self, combat, blob, *, states=()):
        from combat_effects import primary_stat
        from equipment_runtime import flat_equipment_attributes
        from player_save_codec import read_player_attributes
        attrs = read_player_attributes(blob)
        increase = power_at(self.boost, self.stage + 1) - power_at(self.boost, self.stage)
        health = health_at(self.boost, self.stage + 1) - health_at(self.boost, self.stage)
        changes = {3: attrs[3] + increase, 4: attrs[4] + health // 10, 5: attrs[5] + increase}
        changes[7] = combat._vital_limits(blob, {**attrs, **changes}, states)[0]
        if attrs[33] != 2 and attrs[42] != 10:
            spirit = primary_stat(combat, states, 2, changes[5] + flat_equipment_attributes(combat, blob)[2])
            changes[8] = spirit * 10 + attrs.get(13, 0)
        return {i: v for i, v in changes.items() if v > attrs.get(i, 0)}

    def progress(self, targets, now):
        npc = targets.get(self.actor)
        if npc is None:
            return {"phase": "supply" if self.waiting else "cleared"}
        if npc.health:
            return {"phase": "active", "hp": npc.health, "max_hp": npc.max_health}
        seconds = max(0, math.ceil(npc.remove_at - now)) if npc.remove_at is not None else 0
        phase = "loot" if npc.rolled_drops and not npc.looted else "cleanup"
        return {"phase": phase, "seconds": seconds}

    def conditions(self, targets):
        npc = targets[self.actor]
        rules = npc.sentry.rules
        missing = {option.key: option.error for rule in rules for option in rule.options if option.error}
        ready = sum(not any(o.error for o in rule.options) for rule in rules)
        # Share the AI's single-precision boundaries. A matching rule is a
        # possible choice, not proof that the boss rolled or cast its skill.
        hp_rules = [rule for rule in rules if rule.kind == 10]
        active = [{"low": rule.low, "high": rule.high,
                   "missing": [option.key for option in rule.options if option.error]}
                  for rule in hp_rules if rule.matches(npc, None, 0)]
        upcoming = max((rule.high for rule in hp_rules
                        if npc.health * 100 > rule.high * npc.max_health), default=None)
        return {"ready": ready, "total": len(rules), "unavailable": missing,
                "active_hp_rules": active, "next_hp": upcoming}

    def can_advance(self, scene):
        return bool(self.waiting) and self.actor not in scene.trial_combat.crystals and scene.next_player_auto_id <= 65535

    def advance(self, scene):
        if not self.can_advance(scene):
            return False
        self.spawn(scene.refresh_objects, scene.trial_combat.crystals, scene.next_player_auto_id)
        scene.next_player_auto_id += 1
        return True
