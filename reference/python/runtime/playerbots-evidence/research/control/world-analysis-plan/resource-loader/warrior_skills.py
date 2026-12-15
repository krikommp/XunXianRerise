"""Warrior method events and ranked state projections for unmodified skills."""

from dataclasses import dataclass
from combat_effects import register_effect, taunt_child
from read_table import parse_int, typed_value

WARRIOR_SELF = (2008, 2009, 2010, 2011, 2012, 2031)
WAR_CRY = 2009
IMPACT = 2030
DASHES = (IMPACT, 2055)
TAUNT = 53


@dataclass(frozen=True)
class Charge:
    start: float
    speed: float
    offset: float
    period: float


def compile_warriors(combat):
    from trial_combat import STEP_SECONDS, TrialSkill

    def row(t, i):
        return combat.manager.table(t).row(i).cells

    def events(m, kind):
        return [e for i in typed_value(m[2], 4) if (e := row(192, i))[2] == kind]

    combat.rage_gains = {}
    combat.charges = {}
    combat.warrior_effects = {}
    combat.extra_threat = {}
    compile_thunder(combat, row, events)
    # Method index, number of ranks. Damage and cost are resolved independently.
    profiles = {2005: (1, 10), 2007: (0, 1), 2008: (0, 1), 2009: (0, 1),
                2010: (0, 3), 2011: (0, 1), 2012: (0, 10), 2029: (1, 9),
                2030: (1, 1), 2031: (0, 8), 2042: (1, 5), 2055: (0, 3), 2061: (1, 1)}
    for key, (index, count) in profiles.items():
        group = row(190, key)
        ranks = row(209, key)
        methods = [row(191, k) for k in typed_value(group[2], 4)]
        m = methods[index]
        if group[10] != "2048" or (group[23] == "4") != (key in WARRIOR_SELF):
            raise ValueError(f"unexpected warrior targeting {key}")
        before = sum(parse_int(part[6]) for part in methods[:index]) * STEP_SECONDS
        animation = sum(parse_int(part[6]) for part in methods) * STEP_SECONDS
        speed = 0
        contact = None
        arc = 180
        if key == 2042:
            delay, speed = combat.projectile(m, event_table=192)
        else:
            hit, = events(m, "10001")
            delay = parse_int(hit[3]) * STEP_SECONDS
            contact = parse_int(hit[5]) * combat.metres_per_yard
            arc = parse_int(hit[7])
        if key == 2061 and m[59] != "1":
            raise ValueError("missing defense substitution flag")
        if key in DASHES:
            motion, = events(m, "10007")
            redirect, = events(m, "10010")
            if motion[4] != "8" or redirect[4] != "2":
                raise ValueError("unexpected charge motion")
            combat.charges[key] = Charge(parse_int(motion[3]) * STEP_SECONDS, parse_int(motion[6]) / 1000,
                                         parse_int(redirect[7] or "0") * combat.metres_per_yard,
                                         delay if hit[1] == "1" else 0)
        gains = events(m, "20010")
        if gains:
            gain, = gains
            if gain[4] != "1" or gain[3] != "0":
                raise ValueError("unexpected warrior resource event")
            combat.rage_gains[key] = parse_int(gain[5])
        amounts = []
        for rank in range(1, count + 1):
            offset = 13 * (rank - 1)
            damage = parse_int(ranks[7 + offset] or "0") if m[31] == "-20001" else 0
            cost = parse_int(ranks[12 + offset] or "0") if any(part[40] == "-20001" for part in methods[:index+1]) else 0
            amounts.append((damage, cost))
            if m[45] == "-20001":
                combat.extra_threat[key, rank] = parse_int(ranks[16 + offset] or "0")
            if m[20] != "100" or key == 2011:
                continue
            state = parse_int(ranks[15 + offset]) if m[19] == "-20001" else parse_int(m[19])
            family = row(205, state)
            # Negative child references are talent additions absent in the practice profiles.
            child = (taunt_child(combat.manager, state) if state == TAUNT
                     else row(204, typed_value(family[3], 4)[0]))
            effect = register_effect(combat, state, child)
            combat.warrior_effects[key, rank] = effect
            if key == IMPACT:
                if child[3] != "1401":
                    raise ValueError("charge must apply stun")
                combat.stuns[key] = state, effect.duration
        damage, cost = amounts[0]
        combat.requirements[2, key] = combat.requirements[2, 2003]
        combat.skills[key] = TrialSkill(
            combat._value(methods[0][10], 9) * combat.metres_per_yard,
            parse_int(group[20]), combat._value(group[21], 13), damage, cost, 0,
            before, before + delay, speed, repeat_delay=animation,
            auto_approach=bool(parse_int(group[5]) & 2), resource=9, physical_percent=parse_int(m[32] or "0"),
            contact_reach=contact, contact_arc=arc, target_limit=parse_int(m[11]), higher_ranks=tuple(amounts[1:]))


def compile_thunder(combat, row, events):
    from trial_combat import TrialSkill, STEP_SECONDS as step

    for key, count in ((2002, 10), (2044, 3)):
        group = row(190, key)
        ids = typed_value(group[2], 4)
        methods = [row(191, i) for i in ids]
        ranks = row(209, key)
        amounts = []
        for rank in range(count):
            offset = rank * 13
            amounts.append((parse_int(ranks[offset + 7]), parse_int(ranks[offset + 12])))
            combat.extra_threat[key, rank + 1] = parse_int(ranks[offset + 16])
        damage, cost = amounts[0]
        paid = parse_int(methods[0][6]) * step
        combat.requirements[2, key] = combat.requirements[2, 2003]
        reach = parse_int(methods[0][10]) * combat.metres_per_yard
        if key == 2002:
            jump, = events(methods[0], "10006")
            normal, = events(methods[2], "10002")
            lucky, = events(methods[6], "10002")
            branch = ids.index(parse_int(jump[7]))
            release = paid + parse_int(methods[1][6]) * step
            unit = row(199, parse_int(normal[4]))
            hit = row(200, parse_int(unit[2]))
            if hit[2:5] != ("10001", "0", "1") or methods[2][16] != "1":
                raise ValueError("unexpected thunder impact")
            combat.thunder_radius = parse_int(hit[5]) * combat.metres_per_yard
            # The area hit is inside the final swing. Both state variants
            # on each path must agree on the end of that swing.
            if methods[2][6] != methods[3][6] or methods[5][6] != methods[6][6]:
                raise ValueError("inconsistent thunder recovery")
            combat.skills[key] = TrialSkill(
                reach, parse_int(group[20]), combat._value(group[21], 13), damage, cost, 0,
                paid, release + parse_int(normal[3]) * step, 0, auto_approach=True, resource=9,
                physical_percent=parse_int(methods[2][32]), higher_ranks=tuple(amounts[1:]),
                jump_chance=parse_int(jump[5]), jump_method=128 | branch, jump_delay=paid,
                alternate_release_delay=paid + (parse_int(methods[branch][6]) + parse_int(lucky[3])) * step,
                repeat_delay=release + parse_int(methods[2][6]) * step,
                alternate_recovery=paid + (parse_int(methods[branch][6]) + parse_int(methods[6][6])) * step,
                target_limit=parse_int(methods[2][11]), knockdown=parse_int(methods[2][17]) * step)
        else:
            first, second, last = methods[1:]
            start, = events(first, "20018")
            slam, = events(last, "10002")
            move, = events(last, "10007")
            def child_delay(event):
                child = row(199, parse_int(event[4]))
                hit, = [v for n in typed_value(child[2], 4) if (v := row(200, n))[2] == "10001"]
                return (parse_int(event[3]) + parse_int(hit[3])) * step

            if (first[19], second[19], last[16]) != ("484", "10126", "1"):
                raise ValueError("unexpected three-stage strike")
            launch, speed = combat.projectile(second, event_table=192)
            middle = paid + parse_int(first[6]) * step
            landing = middle + parse_int(second[6]) * step
            combat.prison_steps = (paid + child_delay(start), middle + launch, speed,
                                   landing + parse_int(move[3]) * step, parse_int(move[6]) / 1000,
                                   landing + child_delay(slam))
            combat.skills[key] = TrialSkill(
                reach, parse_int(group[20]), -parse_int(group[21]) - 100000, damage, cost, 0,
                paid, paid + child_delay(start), 0, auto_approach=True, resource=9, physical_percent=80,
                higher_ranks=tuple(amounts[1:]), knockdown=parse_int(last[17]) * step,
                repeat_delay=landing + parse_int(last[6]) * step)
