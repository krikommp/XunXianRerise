"""Qiankun contact attacks and rolling ring trajectories."""
from dataclasses import dataclass, field, replace
from combat_critical import HealingRoll

from combat_units import line_path
from combat_effects import register_effect
from method_groups import method_unit
from read_table import parse_float, parse_int, typed_value

RING_HEALS = (3114, 3115)
RING_AREA = 3103
RING_PULL = 3097
RING_ROLL = 3107
RING_BLEED = (3104, 3106)


@dataclass
class RingFlight:
    skill: int
    target: int
    generation: int
    at: float
    visited: tuple = ()
    heal_roll: HealingRoll = field(default_factory=HealingRoll)


def compile_rings(combat):
    from trial_combat import TrialSkill, STEP_SECONDS, as_f32

    def row(table, key):
        return combat.manager.table(table).row(key).cells

    def event(action, kind):
        match, = [e for i in typed_value(action[2], 4) if (e := row(195, i))[2] == kind]
        return match

    for key, index in ((RING_PULL, 0), (RING_AREA, 2), (3104, 1), (3106, 0), (RING_ROLL, 3)):
        group = row(193, key)
        ranks = row(209, key)
        methods = [row(194, i) for i in typed_value(group[2], 4)]
        action = methods[index]
        start = sum(parse_int(m[6]) for m in methods[:index])
        cost, = [parse_int(m[50]) for m in methods[:index+1] if m[50] not in ("", "0")]
        amounts = [(parse_int(v or "0"), cost) for v in ranks[7::13] if v or key == RING_PULL]
        mark = event(action, "20024")
        if mark[5] != "13501" or (group[23] == "4") != (key == RING_AREA):
            raise ValueError(f"invalid ring method {key}")
        chain = replace(combat.skills[3095].seals, gain_steps=(parse_int(mark[3]),) * 2)
        chance = jump = arc = 0
        reach = alternate = alternate_recovery = None
        if key == RING_ROLL:
            roll = event(methods[index - 1], "10006")
            alt = methods[index + 1]
            if roll[4] != "8" or alt[1] != roll[7] or event(alt, "20024")[5] != "13506":
                raise ValueError("unexpected giant ring branch")
            chance, jump = parse_int(roll[5]), 128 | (index + 1)
            for lucky, branch in enumerate((action, alt)):
                launch = event(branch, "10002")
                child = row(226, parse_int(launch[4]))
                hit, = [e for i in typed_value(child[2], 4) if (e := row(227, i))[2] == "10001"]
                if child[3] != "2" or hit[1] != "1" or hit[4] != "1":
                    raise ValueError("unexpected giant ring geometry")
                combat.line_shots[key, bool(lucky)] = line_path(
                    combat, event(branch, "10010")[7], child, hit, branch[11])
                if lucky:
                    alternate = (start + parse_int(launch[3])) * STEP_SECONDS
                    alternate_recovery = (start + parse_int(branch[6])) * STEP_SECONDS
                else:
                    release = parse_int(launch[3])
        else:
            hit = event(action, "10001")
            release = parse_int(hit[3])
            reach, arc = parse_int(hit[5]) * combat.metres_per_yard, parse_int(hit[7])
        if key in (RING_PULL, RING_ROLL, RING_AREA):
            state = parse_int(action[19])
            effect = row(204, parse_int(row(205, state)[3]))
            if key == RING_AREA:
                combat.ring_slow = register_effect(combat, state, effect)
                combat.player_areas[key] = combat.definitions.player_probes(193, key, combat.metres_per_yard, slot=index)
            else:
                if effect[3] != "1401":
                    raise ValueError("invalid ring control")
                combat.stuns[key] = state, parse_int(effect[2])
        if key == 3104:
            combat.bone_mark = parse_int(action[22])
            combat.bone_duration = parse_int(row(204, parse_int(row(205, combat.bone_mark)[3]))[2])
        for rank, threat in enumerate(ranks[16::13], 1):
            combat.extra_threat[key, rank] = parse_int(threat or "0")
        combat.skills[key] = TrialSkill(
            parse_int(methods[0][10]) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, start * STEP_SECONDS, (start + release) * STEP_SECONDS, 0,
            (start + parse_int(action[6])) * STEP_SECONDS, alternate, auto_approach=key != RING_AREA, resource=25,
            target_shift=combat.definitions[193, key].methods[index].target_shift(),
            physical_percent=combat._value(action[32], 15), spell_percent=combat._value(action[34], 16),
            spell_scaling=parse_int(ranks[2]), jump_chance=chance, jump_method=jump, jump_delay=start * STEP_SECONDS,
            seals=chain, contact_reach=reach, contact_arc=arc, target_limit=parse_int(action[11]),
            alternate_recovery=alternate_recovery,
            knockdown=parse_int(action[17]) * STEP_SECONDS if action[16] == "1" else 0,
            higher_ranks=tuple(amounts[1:]) if key != RING_PULL else ())
        combat.requirements[10, key] = combat.requirements[10, 3095]

    from combat_series import Stage
    combat.jump_chain = tuple(register_effect(combat, k, row(204, parse_int(row(205, k)[3])))
                              for k in typed_value(row(205, 13554)[14], 4))
    combat.ring_heal = register_effect(combat, 13507, row(204, 13507))
    combat.ring_stamina = parse_int(row(204, 13507)[16])
    for key, index in ((3096, 2), (3100, 2), (3102, 1), (3105, 1), (3112, 1), (3114, 3), (3115, 2), (3124, 0)):
        group = row(193, key)
        ranks = row(209, key)
        ids = typed_value(group[2], 4)
        methods = [row(194, i) for i in ids]
        action = methods[index]
        start = sum(parse_int(m[6]) for m in methods[:index])
        end = start + parse_int(action[6])
        raw, = [m[50] for m in methods[:index+1] if m[50] not in ("", "0")]
        cost = combat._value(raw, 33)
        amounts = []
        for rank, v in enumerate(ranks[(8 if key in RING_HEALS else 7)::13], 1):
            if not v and rank > 1:
                break
            amounts.append((parse_int(v or "0"), cost))
            combat.extra_threat[key, rank] = parse_int(ranks[16+13*(rank-1)] or "0")
            if key == 3096:
                first = parse_int(ranks[15+13*(rank-1)])
                combat.bolt_effects[key, rank] = tuple(
                    register_effect(combat, g, row(204, parse_int(row(205, g)[3])))
                    for g in typed_value(row(205, first)[14], 4))
        chance = jump = speed = release = 0
        chain = alternate = contact = None
        if key not in (3102, 3112, 3124):
            mark = event(action, "20024")
            chain = replace(combat.skills[3095].seals, gain_steps=(parse_int(mark[3]),) * 2)
            if key != 3105:
                roll = event(methods[index-1], "10006")
                if roll[4] != "8" or roll[7] != methods[index+1][1]:
                    raise ValueError(f"unexpected ring roll {key}")
                jump, chance = 128 | (index+1), parse_int(roll[5])
        if key == 3102:
            move = event(action, "10007")
            combat.leap = (parse_int(event(action, "10010")[7]) * combat.metres_per_yard,
                           parse_int(move[6])/1000, parse_int(event(action, "10001")[3])*STEP_SECONDS,
                           parse_int(event(action, "20008")[3])*STEP_SECONDS)
            release = parse_int(move[3])
        elif key == 3115:
            release = parse_int(event(action, "10001")[3])
            contact = parse_int(event(action, "10001")[5]) * combat.metres_per_yard
        elif key == 3112:
            stages, marks = [], []
            prior = start
            for j, m in enumerate(methods[1:4]):
                marks.append((prior + parse_int(event(m, "20024")[3])) * STEP_SECONDS)
                if not j:
                    delay, velocity = combat.projectile(m, event_table=195)
                else:
                    shot = event(m, "10002")
                    delay = parse_int(shot[3])*STEP_SECONDS
                    velocity = as_f32(parse_float(row(226, parse_int(shot[4]))[8]))
                state = parse_int(m[19] or "0")
                if state:
                    register_effect(combat, state, row(204, parse_int(row(205, state)[3])))
                    combat.series_control.add(state)
                stages.append(Stage(prior*STEP_SECONDS + delay, 0, velocity, 0, parse_int(m[11]),
                                    -parse_int(m[32])-100000, parse_int(m[34]), 0, state,
                                    parse_int(m[17])*STEP_SECONDS if m[16] == "1" else 0, 0, True, False))
                prior += parse_int(m[6])
            end = prior
            combat.ring_marks = marks
            combat.series[key] = tuple(stages)
            combat.line_shots[key, False] = combat.line_shots[RING_ROLL, False]
        else:
            shot = event(action, "10002")
            release = parse_int(shot[3])
            unit_id = parse_int(shot[4])
            unit, event_table = method_unit(combat.manager, unit_id)
            speed = as_f32(parse_float(unit[8]))
            if key in (3096, 3114):
                path, = [e for j in typed_value(unit[2], 4) if (e := row(event_table, j))[2] == "10015"]
                if key == 3096:
                    combat.bounce = parse_int(path[4]), parse_int(path[7])*combat.metres_per_yard
                else:
                    combat.heal_bounce = parse_int(path[4]), parse_int(path[7])*combat.metres_per_yard
                    contact = parse_int(action[10])*combat.metres_per_yard
            if key == 3100:
                path, = [e for j in typed_value(unit[2], 4) if (e := row(event_table, j))[2] == "10001"]
                for lucky in (False, True):
                    combat.line_shots[key, lucky] = line_path(combat, event(action, "10010")[7], unit, path, action[11])
            if key == 3105:
                fire, = [e for j in typed_value(unit[2], 4) if (e := row(event_table, j))[2] == "10002"]
                projectile, _ = method_unit(combat.manager, parse_int(fire[4]))
                speed = as_f32(parse_float(projectile[8]))
                interval = parse_int(fire[3])
                combat.ring_volley = tuple(range(interval, parse_int(unit[4])+1, interval))
                release = combat.ring_volley[0]
                end += parse_int(methods[index+1][6])
            if key == 3124:
                combat.full_mark = parse_int(event(action, "20024")[3])*STEP_SECONDS
                split, = [e for j in typed_value(unit[2], 4) if (e := row(event_table, j))[2] == "10002"]
                child, split_table = method_unit(combat.manager, parse_int(split[4]))
                path, = [e for j in typed_value(child[2], 4) if (e := row(split_table, j))[2] == "10001"]
                combat.split_ring = (parse_int(split[3])*STEP_SECONDS, parse_int(path[5])*combat.metres_per_yard,
                                     parse_float(child[8]), parse_int(action[11]))
        cooldown = 300 if group[21] == "-100300" else combat._value(group[21], 13)
        combat.skills[key] = TrialSkill(
            parse_int(methods[0][10])*combat.metres_per_yard, parse_int(group[20]), cooldown, *amounts[0], 0,
            start*STEP_SECONDS, (start+release)*STEP_SECONDS, speed, end*STEP_SECONDS,
            (start+release)*STEP_SECONDS if chance else None, resource=25, auto_approach=key not in (3102, 3115),
            target_shift=combat.definitions[193, key].methods[index].target_shift(),
            physical_percent=0 if key == 3112 else combat._value(action[32], 15),
            spell_percent=combat._value(action[34], 16), spell_scaling=parse_int(ranks[2] or "100"),
            jump_chance=chance, jump_method=jump, jump_delay=start*STEP_SECONDS, seals=chain, contact_reach=contact,
            higher_ranks=tuple(amounts[1:]))
        combat.requirements[10, key] = combat.requirements[10, 3095]
