"""Delayed hit methods with a single targeted 20018 release."""

from dataclasses import replace

from combat_effects import register_effect, replace_effect
from read_table import parse_int, typed_value

RANGED_ROWS = (
    # career, action, equipment reference, rank count
    (1, 2043, 2015, 5), (1, 2056, 2015, 3), (4, 3071, 3005, 3),
    (6, 4061, 4001, 3), (7, 5048, 5033, 10), (7, 5034, 5033, 1),
    (8, 5046, 5005, 8), (8, 5067, 5005, 3),
)
STATE_ONLY = (5034, 5046, 5048, 5067)


def compile_ranged(combat):
    from trial_combat import GROUP_TABLE, STEP_SECONDS, TrialSkill

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    combat.ranged_effects = {}
    combat.on_hit_loss = {}
    for career, key, weapon, count in RANGED_ROWS:
        table = GROUP_TABLE[key // 1000]
        group = row(table, key)
        ranks = row(209, key)
        methods = [row(table + 1, k) for k in typed_value(group[2], 4)]
        combat.requirements[career, key] = combat.requirements[career, weapon]
        if group[10] != "2048" or group[6] not in ("73", "88"):
            raise ValueError(f"invalid ranged targeting {key}")
        if key == 3071:
            effect = combat._value(methods[1][19], 17)
            child = row(204, parse_int(row(205, effect)[3]))
            if child[3] != "1401" or methods[1][19:21] != methods[2][19:21]:
                raise ValueError("unexpected Wuwang stun")
            combat.stuns[key] = effect, parse_int(child[2])
            skill = combat._strike(key, ranks=count)
            finish = parse_int(methods[3][6]) * STEP_SECONDS
            combat.skills[key] = replace(skill, repeat_delay=skill.repeat_delay + finish,
                                         alternate_recovery=skill.alternate_recovery + finish)
            continue
        field, column, resource = (40, 12, 9) if career == 1 else (39, 11, 8)
        method, = [m for m in methods if m[field] == "-20001"]
        paid = sum(parse_int(m[6]) for m in methods[:methods.index(method)]) * STEP_SECONDS
        delay, speed = combat.projectile(method, event_table=table + 2)
        amounts = []
        for rank in range(1, count + 1):
            offset = (rank - 1) * 13
            damage = sum(parse_int(ranks[i + offset] or "0") for f, i in ((31, 7), (33, 8)) if method[f] == "-20001")
            amounts.append((damage, parse_int(ranks[column + offset])))
            if method[45] == "-20001":
                combat.extra_threat[key, rank] = parse_int(ranks[16 + offset] or "0")
            if key in (2056, 5034, 5046):
                state = parse_int(ranks[15 + offset])
                child = row(204, parse_int(row(205, state)[3]))
                effect = register_effect(combat, state, child)
                combat.ranged_effects[key, rank] = effect
                if key == 5046:
                    if child[3] != "31":
                        raise ValueError("unexpected additional HP loss")
                    combat.on_hit_loss[state] = parse_int(child[4])
        combat.skills[key] = TrialSkill(
            combat._value(methods[0][10], 9) * combat.metres_per_yard, parse_int(group[20]),
            combat._value(group[21], 13), *amounts[0], 0, paid, paid + delay, speed,
            repeat_delay=sum(parse_int(m[6]) for m in methods) * STEP_SECONDS,
            auto_approach=bool(parse_int(group[5]) & 2), resource=resource,
            physical_percent=combat._value(method[32], 15) if key not in STATE_ONLY else 0,
            spell_percent=combat._value(method[34], 16) if key not in STATE_ONLY else 0,
            spell_scaling=parse_int(ranks[2] or "100"), higher_ranks=tuple(amounts[1:]))

    combat.bolt_effects = {}
    for career, key, starter, index, count in (
            (1, 2018, 2015, 2, 6), (7, 5035, 5033, 3, 10), (8, 5056, 5005, 3, 3),
            (9, 4073, 4071, 3, 10), (9, 4075, 4071, 4, 10)):
        table = GROUP_TABLE[key // 1000]
        methods = [row(table + 1, i) for i in typed_value(row(table, key)[2], 4)]
        method = methods[index]
        ranks = row(209, key)
        if method[19:21] != ("-20001", "100"):
            raise ValueError(f"unexpected impact state {key}")
        for rank in range(1, count + 1):
            base = (rank - 1) * 13
            combat.extra_threat[key, rank] = parse_int(ranks[16 + base] or "0")
            if key == 4073:
                continue
            group = parse_int(ranks[15 + base])
            info = row(205, group)
            groups = typed_value(info[14], 4) if key == 5035 else (group,)
            effects = []
            for state in groups:
                components = [row(204, i) for i in typed_value(row(205, state)[3], 4)]
                duration = max(parse_int(e[2] or "0") for e in components)
                effects.append(register_effect(combat, state, components[0], duration))
            combat.bolt_effects[key, rank] = tuple(effects)
        frames = sum(parse_int(m[6]) for m in methods[:index + 1])
        combat.skills[key] = replace(combat._strike(key, ranks=count), repeat_delay=frames * STEP_SECONDS)
        combat.requirements[career, key] = combat.requirements[career, starter]


def apply_bolt_effect(session, combat, npc, key, rank, now):
    chain = combat.bolt_effects[key, rank]
    active = next((i for i, state in enumerate(chain) if state.group in npc.effects), -1)
    state = chain[min(active + 1, len(chain) - 1)]
    replace_effect(combat, npc.effects, state)
    session.grant_npc_effect(combat, npc, state.group, now, state.duration)
