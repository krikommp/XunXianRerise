"""Luosha scroll attacks, taunts, periodic recovery and Bloodlust."""
from dataclasses import dataclass
from combat_effects import register_effect, taunt_child
from combat_units import unit_hit_frames
from read_table import parse_float, parse_int, typed_value

SCROLL_SELF = (2024, 2027, 2036)
SCROLL_ACTIONS = (*SCROLL_SELF, 2020, 2026)


@dataclass
class GhostField:
    origin: tuple
    started: float
    next_step: int = 0


def compile_scroll(combat):
    from trial_combat import Regeneration, TrialSkill, STEP_SECONDS, as_f32

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def events(m, kind, table=192):
        return [e for n in typed_value(m[2], 4) if (e := row(table, n))[2] == kind]

    def effect(group):
        return register_effect(combat, group, row(204, parse_int(row(205, group)[3].split("*")[0])))

    combat.bloodlust = {}
    combat.blood_decay = {}
    for key, index in ((2020, 2), (2021, 1), (2022, 3), (2024, 1), (2026, 0), (2027, 0), (2036, 0), (2062, 2)):
        group = row(190, key)
        ranks = row(209, key)
        ids = typed_value(group[2], 4)
        methods = [row(191, i) for i in ids]
        action = methods[index]
        start = sum(parse_int(m[6]) for m in methods[:index] if m[1] != "20188")
        end = start + parse_int(action[6])
        chance = jump = speed = 0
        alternate = reach = None
        release = 0
        count = 1 if key in (2022, 2026, 2062) else 10
        amounts = []
        for rank in range(1, count + 1):
            offset = (rank - 1) * 13
            amounts.append((parse_int(ranks[7+offset] or "0"), parse_int(ranks[12+offset] or "0")))
            combat.extra_threat[key, rank] = parse_int(ranks[16+offset] or "0")
            if key in (2021, 2024, 2027, 2036):
                state = parse_int(ranks[15+offset])
                info = row(205, state)
                if key == 2024:
                    buff = effect(state)
                    child = row(204, parse_int(info[3]))
                    if child[12] != "1":
                        raise ValueError("invalid possession heal")
                    combat.regeneration[key, rank] = Regeneration(
                        state, buff.family, parse_int(info[7]), buff.duration, parse_int(child[10]), parse_int(child[13]), 0)
                else:
                    chain = tuple(effect(g) for g in typed_value(info[14], 4))
                    if key == 2036:
                        combat.bloodlust[rank] = chain
                        for e in chain[1:]:
                            combat.blood_decay[e.group] = parse_int(row(205, e.group)[16])
                    else:
                        combat.bolt_effects[key, rank] = chain
        if key in (2022, 2024, 2026, 2036):
            hit, = events(action, "10001")
            release = parse_int(hit[3])
            reach = parse_int(hit[5]) * combat.metres_per_yard
        if key == 2020:
            choice, = events(methods[1], "10006")
            jump, chance = ids.index(parse_int(choice[7])) | 128, parse_int(choice[5])
            combat.claw_volley = []
            for branch in ((action,), methods[3:5]):
                shots = []
                prior = 0
                for m in branch:
                    shots.extend(prior + parse_int(e[3]) for e in events(m, "20018") if e[4] == "257")
                    prior += parse_int(m[6])
                if len(shots) != 3:
                    raise ValueError("invalid claw volley")
                combat.claw_volley.append(tuple(sorted(shots)))
            speed = as_f32(parse_int(events(row(199, 257), "20017", 200)[0][4]) / 10000)
            release = combat.claw_volley[0][0]
            alternate = (start + combat.claw_volley[1][0]) * STEP_SECONDS
        elif key in (2021, 2062):
            launch, = events(action, "10002")
            release = parse_int(launch[3])
            if key == 2021:
                launch, = events(row(226, parse_int(launch[4])), "10002", 227)
                release += parse_int(launch[3])
                end += parse_int(methods[2][6])
            else:
                combat.soul_power = [(parse_int(e[5]), ids.index(parse_int(e[7])),
                                      parse_int(row(191, parse_int(e[7]))[32])) for e in events(methods[1], "10006")]
                end += parse_int(methods[-1][6])
            speed = as_f32(parse_float(row(226 if key == 2021 else 199, parse_int(launch[4]))[8]))
        elif key == 2022:
            control = effect(parse_int(action[19]))
            combat.stuns[key] = control.group, control.duration
        elif key == 2026:
            state = parse_int(action[19])
            combat.scroll_taunt = register_effect(combat, state, taunt_child(combat.manager, state))
            end += parse_int(methods[1][6])
        elif key == 2027:
            state = parse_int(action[19])
            combat.ghost_taunt = register_effect(combat, state, taunt_child(combat.manager, state))
            combat.ghost_steps = []
            for i, m in enumerate(methods[:2]):
                launch, = events(m, "10002")
                bank = 226 if i == 0 else 199
                unit = row(bank, parse_int(launch[4]))
                hit, = events(unit, "10001", bank+1)
                offset = parse_int(launch[3]) + (parse_int(action[6]) if i else 0)
                for step in unit_hit_frames(unit, hit):
                    combat.ghost_steps.append(((step+offset)*STEP_SECONDS, parse_int(hit[5])*combat.metres_per_yard,
                                               parse_int(m[11]), i))
            combat.ghost_steps.sort(key=lambda event: event[0])
            end = sum(parse_int(m[6]) for m in methods)
        elif key == 2036:
            gain, = events(action, "20010")
            combat.blood_gain = parse_int(gain[5])
            release = parse_int(gain[3])
            end += parse_int(methods[1][6])
        combat.skills[key] = TrialSkill(
            combat._value(methods[0][10], 9)*combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, start*STEP_SECONDS if key != 2062 else 0, (start+release)*STEP_SECONDS,
            speed, end*STEP_SECONDS, alternate, auto_approach=key not in SCROLL_SELF, resource=9,
            target_shift=combat.definitions[190, key].methods[index].target_shift(),
            physical_percent=100 if action[32] == "-100100" else parse_int(action[32] or "0"),
            jump_chance=chance, jump_method=jump, jump_delay=start*STEP_SECONDS, contact_reach=reach,
            higher_ranks=tuple(amounts[1:]))
        combat.requirements[1, key] = combat.requirements[1, 2015]
