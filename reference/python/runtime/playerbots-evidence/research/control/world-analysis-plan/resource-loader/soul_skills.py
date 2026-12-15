"""Soul stance, bells, healing and death protection for Youming."""

from dataclasses import dataclass, field
from combat_critical import HealingRoll
from combat_effects import register_effect
from combat_units import unit_hit_frames
from read_table import parse_int, parse_float, typed_value

SOUL_REQUIRED = (5011, 5019, 5045)
SOUL_CHARMS = (5013, 5014, 5079)
SOUL_SELF = (5007, 5044)
SOUL_AREAS = (5017, 5018, 5019, 5043)
SOUL_STATES = (5011, 5016, 5017)


@dataclass
class SoulHealing:
    point: tuple
    at: float
    percent: int
    heal_roll: HealingRoll = field(default_factory=HealingRoll)


def stance(combat, peer):
    return next((g for g in getattr(combat, "soul_stances", ()) if g in peer.timed_buffs), None)


def compile_soul(combat):
    from trial_combat import TrialSkill, STEP_SECONDS

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def event(m, kind, table=189):
        e, = [e for i in typed_value(m[2], 4) if (e := row(table, i))[2] == kind]
        return e

    combat.soul_stances = set()
    combat.soul_areas = {}
    combat.soul_effects = {}
    combat.soul_revive = parse_int(row(204, 14101)[4])
    combat.fate_health = parse_int(row(204, 8259)[4])
    combat.fate_after = tuple(register_effect(combat, i, row(204, i)) for i in typed_value(row(205, 8259)[28], 4))
    for key, count, index in ((5006, 1, 1), (5007, 4, 1), (5009, 10, 5), (5011, 3, 2), (5013, 1, 2),
                              (5014, 6, 1), (5016, 2, 2), (5017, 1, 1), (5018, 4, 1), (5019, 8, 2),
                              (5043, 9, 4), (5044, 9, 2), (5045, 2, 2), (5079, 1, 1)):
        group, ranks = row(187, key), row(209, key)
        ids = typed_value(group[2], 4)
        methods = [row(188, i) for i in ids]
        action = methods[index]
        path = methods[:index]
        if key in (5009, 5016):
            path = path[:-2] + [path[-1]] if key == 5009 else path[:1]
        frames = sum(parse_int(m[6]) for m in path)
        cost = 0 if key == 5079 else 5 if key == 5043 else frames
        repeat = frames + parse_int(action[6])
        delay = frames * STEP_SECONDS
        speed = contact = chance = branch = stamina = 0
        alternate = None
        if key in (5013, 5014, 5045, 5009):
            release, speed = combat.projectile(action, event_table=189)
            delay += release
        elif key in (*SOUL_AREAS, 5011):
            fx = event(action, "10002")
            child = row(199, parse_int(fx[4]))
            delay += parse_int(fx[3])*STEP_SECONDS
            if key in (5011, 5043):
                speed = parse_float(child[8])
                child = row(199, parse_int(event(child, "10002", 200)[4]))
            hit = event(child, "10001", 200)
            contact = parse_int(hit[5])*combat.metres_per_yard
            times = unit_hit_frames(child, hit)
            interval = times[1] - times[0] if len(times) > 1 else 0
            combat.soul_areas[key] = times[0] * STEP_SECONDS, interval * STEP_SECONDS, len(times)
            if key == 5017:
                repeat += parse_int(methods[2][6])
        else:
            hit = event(action, "10001")
            offset = parse_int(hit[3] or "0")
            delay += offset * STEP_SECONDS
            contact = parse_int(hit[5] or "0")*combat.metres_per_yard
            if key == 5044:
                combat.chant = offset*STEP_SECONDS, parse_int(action[12])
                stamina = parse_int(row(204, parse_int(action[19]))[16])
            if key == 5007:
                repeat += parse_int(methods[2][6])
        if key in (5009, 5043):
            gate = 4 if key == 5009 else 2
            roll = event(methods[gate], "10006")
            chance, branch = parse_int(roll[5]), ids.index(parse_int(roll[7]))
            if key == 5009:
                alternate = frames*STEP_SECONDS + combat.projectile(methods[branch], event_table=189)[0]
            else:
                alternate = (cost + 1 + parse_int(event(methods[branch], "10002")[3])) * STEP_SECONDS
        amounts = []
        for rank in range(1, count+1):
            base = 13*(rank-1)
            amounts.append((parse_int(ranks[8+base] or "0"), parse_int(ranks[11+base])))
            combat.extra_threat[key, rank] = parse_int(ranks[16+base] or "0")
            if key in (5006, 5007, 5011, 5013, 5014, 5016, 5017, 5045, 5079):
                group_id = parse_int(ranks[15+base] if action[19] == "-20001" else action[19])
                state = row(205, group_id)
                child = row(204, group_id if key == 5007 else parse_int(state[3].split("*")[0]))
                effect = register_effect(combat, group_id, child)
                combat.soul_effects[key, rank] = effect
                if key == 5007:
                    combat.soul_stances.add(group_id)
        combat.skills[key] = TrialSkill(
            combat._value(methods[0][10], 9)*combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, cost*STEP_SECONDS, delay, speed, repeat*STEP_SECONDS, alternate,
            auto_approach=key not in SOUL_SELF, spell_percent=combat._value(action[34], 16),
            spell_scaling=parse_int(ranks[2] or "100"), jump_chance=chance, jump_method=0x80 | branch,
            jump_delay=(6 if key == 5043 else frames)*STEP_SECONDS, contact_reach=contact or None,
            heal_stamina=stamina, target_limit=parse_int(action[11]), higher_ranks=tuple(amounts[1:]))
        combat.requirements[8, key] = combat.requirements[8, 5005]
