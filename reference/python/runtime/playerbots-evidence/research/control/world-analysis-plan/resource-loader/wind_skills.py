"""Fan methods with a conditional three-seal release."""
from dataclasses import dataclass
from combat_units import line_path
from combat_effects import register_effect
from method_groups import method_unit
from read_table import parse_float, parse_int, typed_value

WIND_SELF = (4063, 4066, 4067, 4069, 4082)
WIND_LOCKS = (7510, 7511, 7513, 7516, 7526)
WIND_ACTIONS = (4063, 4064, 4065, 4066, 4067, 4069, 4070, 4076, 4077, 4082, 4102)


@dataclass
class WindTrap:
    point: tuple
    at: float
    boosted: bool


def compile_wind(combat):
    from trial_combat import TrialSkill, STEP_SECONDS, as_f32

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def effect(group):
        return register_effect(combat, group, row(204, parse_int(row(205, group)[3].split("*")[0])))

    def events(m, kind, table=186):
        return [e for k in typed_value(m[2], 4) if (e := row(table, k))[2] == kind]

    def power(m):
        v = parse_int(m[34] or "0")
        return -v-100000 if -101000 < v < -100000 else combat._value(m[34], 16)

    combat.wind_effects = {}
    combat.wind_choices = {}
    combat.wind_marks = {}
    combat.wind_hits = {}
    combat.wind_burst = {}
    for key, index in zip(WIND_ACTIONS, (2, 1, 2, 1, 2, 1, 3, 3, 4, 1, 1), strict=True):
        group = row(184, key)
        ranks = row(209, key)
        ids = typed_value(group[2], 4)
        methods = [row(185, k) for k in ids]
        action = methods[index]
        start = sum(parse_int(m[6]) for m in methods[:index])
        end = start + parse_int(action[6])
        paid, = [i for i, m in enumerate(methods[:index+1]) if m[39] == "-20001"]
        cost_at = sum(parse_int(m[6]) for m in methods[:paid+int(paid < index)])
        amounts = []
        for rank, cost in enumerate(ranks[11::13], 1):
            if not cost:
                break
            base = 13*(rank-1)
            amounts.append((parse_int(ranks[8+base] or "0"), parse_int(cost)))
            combat.extra_threat[key, rank] = parse_int(ranks[16+base] or "0")
            if key == 4082:
                combat.wind_burst[rank] = effect(parse_int(ranks[15+base]))
        if key not in (4064, 4069, 4082):
            gain, = events(action, "20024")
            remove, = events(methods[index+1], "20006")
            if gain[5] != "7501" or remove[6] != "7503":
                raise ValueError(f"unexpected wind seal {key}")
            combat.wind_marks[key] = tuple((start+parse_int(e[3]))*STEP_SECONDS for e in (gain, remove))
            for alt in (False, True):
                gate = index-1
                roll = next((e for e in events(methods[paid], "10006") if e[4] in ("8", "9")), None)
                if alt and roll:
                    gate = ids.index(parse_int(roll[7]))
                branch, = [e for e in events(methods[gate], "10006") if e[5] == "7503"]
                strong = ids.index(parse_int(branch[7]))
                combat.wind_choices[key, alt] = (ids.index(parse_int(roll[7])) if roll else 0,
                                                 parse_int(roll[5]) if roll and roll[4] == "8" else 0,
                                                 strong, power(methods[strong]))
        if key in (4064, 4065, 4066, 4067, 4102):
            combat.wind_effects[key] = tuple(effect(parse_int(m[19])) for m in methods[index:index+(1 if key == 4064 else 2)])
        if key in (4067, 4070, 4102):
            launch, = events(action, "10002")
            release = parse_int(launch[3])
            child_id = parse_int(launch[4])
            unit, event_table = method_unit(combat.manager, child_id)
            hits = events(unit, "10001", event_table)
            if key == 4102:
                combat.wind_trap = parse_int(unit[4])*STEP_SECONDS, parse_int(hits[0][5])*combat.metres_per_yard
            else:
                path, = [e for e in hits if e[1] == "1"]
                final = next((e for e in hits if e[1] == "4"), None)
                combat.line_shots[key, False] = line_path(
                    combat, events(action, "10010")[0][7], unit, path, action[11], final)
                if key == 4070:
                    combat.wind_spread = parse_int(launch[5]), parse_int(launch[6])
        else:
            hits = events(action, "10001")
            release = parse_int(hits[0][3])
            combat.wind_hits[key] = tuple((parse_int(h[5])*combat.metres_per_yard, parse_int(h[7])) for h in hits)
            if key == 4069:
                combat.storm_effect = effect(parse_int(events(methods[0], "20024")[0][5]))
                end += parse_int(methods[-1][6])
                combat.storm_pulses = parse_int(action[6]) // release, release*STEP_SECONDS
            if key == 4076:
                combat.frost_pulses = parse_int(action[12]), release*STEP_SECONDS
        combat.skills[key] = TrialSkill(
            combat._value(methods[0][10], 9)*combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, cost_at*STEP_SECONDS, (start+release)*STEP_SECONDS, 0, end*STEP_SECONDS,
            target_shift=combat.definitions[184, key].methods[index].target_shift(),
            auto_approach=key not in WIND_SELF, spell_percent=power(action), spell_scaling=parse_int(ranks[2] or "100"),
            target_limit=parse_int(action[11]), higher_ranks=tuple(amounts[1:]),
            knockdown=parse_int(action[18])*STEP_SECONDS if key == 4102 else 0,
            launch_height=parse_int(action[17]) if key == 4102 else 0)
        combat.requirements[9, key] = combat.requirements[9, 4071]
