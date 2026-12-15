"""Lightning mirror methods and delayed seed explosions."""
from dataclasses import dataclass
from combat_units import line_path
from combat_effects import register_effect
from read_table import parse_int, typed_value

MIRROR_AREA = (4004, 4005, 4016)
MIRROR_SELF = (*MIRROR_AREA, 4015, 4039, 4041)
MIRROR_ATTACKS = (*MIRROR_AREA, 4006, 4035, 4101)
MIRROR_BUFFS = (4015, 4038, 4039, 4041)


@dataclass
class ThunderSeed:
    target: int
    generation: int
    at: float
    power: int
    phase: int = 0


def compile_mirror(combat):
    from trial_combat import TrialSkill, STEP_SECONDS

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def events(m, kind, table=186):
        return [e for i in typed_value(m[2], 4) if (e := row(table, i))[2] == kind]

    def power(m):
        value = parse_int(m[34] or "0")
        return -value-100000 if -101000 < value < -100000 else combat._value(m[34], 16)

    combat.mirror_effects = {}
    combat.mirror_shots = {}
    combat.mirror_guard = register_effect(combat, 7204, row(204, 7204))
    for key, index in ((4004, 3), (4005, 2), (4006, 2), (4015, 0), (4016, 2), (4035, 1),
                       (4038, 0), (4039, 2), (4041, 0), (4101, 2), (4010, 2), (4012, 3)):
        group = row(184, key)
        ranks = row(209, key)
        ids = typed_value(group[2], 4)
        methods = [row(185, k) for k in ids]
        action = methods[index]
        paid, = [i for i, m in enumerate(methods[:index+1]) if m[39] == "-20001"]

        def elapsed(n):
            return sum(parse_int(m[6]) for m in methods[:n])

        charge = elapsed(paid + int(paid != index))
        release = elapsed(index)
        limit = parse_int(action[11])
        contact = None
        if key in (*MIRROR_ATTACKS, 4010, 4012):
            jump = next((e for e in events(methods[index-1], "10006") if e[5] == "7001"), None)
            roll = next((e for e in events(methods[paid], "10006") if e[4] == "8"), None)
            for lucky in (False, True):
                gate = ids.index(parse_int(roll[7])) if lucky and roll else index-1
                other = next((e for e in events(methods[gate], "10006") if e[5] == "7001"), None)
                for mirror in (False, True):
                    branch = ids.index(parse_int(other[7])) if mirror and other else gate+1
                    selected = methods[branch]
                    shots = events(selected, "10001" if key in MIRROR_AREA else "10002")
                    times = tuple(sorted((release+parse_int(e[3]))*STEP_SECONDS for e in shots))
                    combat.mirror_shots[key, lucky, mirror] = (
                        ids.index(parse_int(roll[7])) if roll else 0, parse_int(roll[5]) if roll else 0,
                        branch if mirror and jump else 0, power(selected), times)
            if key in (4010, 4012):
                continue
            if key in MIRROR_AREA:
                contact = parse_int(shots[0][5])*combat.metres_per_yard
            elif key in (4006, 4035):
                unit = row(226, parse_int(shots[0][4]))
                checks = events(unit, "10001", 227)
                path, = [e for e in checks if e[1] == "1"]
                final = next((e for e in checks if e[1] == "4"), None)
                combat.line_shots[key, False] = line_path(
                    combat, events(action, "10010")[0][7], unit, path, action[11], final)
            elif key == 4101:
                seed = row(199, 3446)
                hit, = events(row(199, 3486), "10001", 200)
                burst, = events(row(199, 3445), "10001", 200)
                combat.thunder_seed = (parse_int(hit[3])*STEP_SECONDS, parse_int(hit[5])*combat.metres_per_yard,
                                       (parse_int(seed[4])+parse_int(burst[3]))*STEP_SECONDS, power(methods[4]))
            release = round(combat.mirror_shots[key, False, False][-1][0]/STEP_SECONDS)
        else:
            hit, = events(action, "10001")
            release += parse_int(hit[3])
            if key == 4038:
                contact = parse_int(hit[5])*combat.metres_per_yard
        amounts = []
        for rank, raw in enumerate(ranks[11::13], 1):
            if not raw:
                break
            base = (rank-1)*13
            amounts.append((parse_int(ranks[base+8] or "0"), parse_int(raw)))
            combat.extra_threat[key, rank] = parse_int(ranks[base+16] or "0")
            if key in (*MIRROR_BUFFS, 4016, 4005, 4035):
                state = (parse_int(ranks[base+15]) if action[19] == "-20001" else combat._value(action[19], 17))
                parts = [row(204, parse_int(x)) for x in row(205, state)[3].split("*") if x.isdigit()]
                child = parts[0]
                duration = max(parse_int(p[2] or "0") for p in parts)
                buff = register_effect(combat, state, child, duration)
                combat.mirror_effects[key, rank] = buff
                if key in (4005, 4035):
                    combat.stuns[key] = state, duration
                if key == 4041:
                    combat.shields[state] = parse_int(child[4]), typed_value(child[19], 4)[1]
        combat.skills[key] = TrialSkill(
            combat._value(methods[0][10], 9)*combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, charge*STEP_SECONDS, release*STEP_SECONDS, 0,
            elapsed(index+1)*STEP_SECONDS, auto_approach=key not in MIRROR_SELF,
            spell_percent=power(action), spell_scaling=parse_int(ranks[2] or "100"), contact_reach=contact,
            target_limit=limit, higher_ranks=tuple(amounts[1:]),
            knockdown=parse_int(action[17])*STEP_SECONDS if action[16] == "1" else 0)
        combat.requirements[6, key] = combat.requirements[6, 4001]
