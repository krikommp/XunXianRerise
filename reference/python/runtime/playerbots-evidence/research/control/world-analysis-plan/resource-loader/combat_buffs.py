"""Self and party buffs for the solo field practice scene."""
from read_table import parse_int, typed_value
from combat_effects import StateDispel, register_effect

# Career, starter requirement, index of the state-producing method.
BUFF_METHODS = {
    2023: (1, 2015, 0), 2025: (1, 2015, 1), 2038: (1, 2015, 0),
    3110: (10, 3095, 0), 3111: (10, 3095, 2),
    4036: (5, 4014, 2), 4019: (6, 4001, 2), 4047: (6, 4001, 0),
    4068: (9, 4071, 1), 4074: (9, 4071, 0), 4080: (9, 4071, 2),
}


def compile_buffs(combat):
    from trial_combat import GROUP_TABLE, TrialSkill, STEP_SECONDS

    def row(table, key):
        return combat.manager.table(table).row(key).cells

    combat.buffs = {}
    combat.mana_pulses = {}
    combat.shields = {}
    for key, (career, starter, index) in BUFF_METHODS.items():
        table = GROUP_TABLE[key // 1000]
        group = row(table, key)
        ranks = row(209, key)
        methods = [row(table+1, k) for k in typed_value(group[2], 4)]
        method = methods[index]
        events = [row(table+2, i) for i in typed_value(method[2], 4)]
        hit, = [e for e in events if e[2] == "10001"]
        purges = [e for e in events if e[1:3] == ("2", "20006")]
        if purges:
            purge, = purges
            combat.hit_dispels[key] = StateDispel.on_hit(combat, purge, recipient="0" if hit[4] == "3" else "2")
        if group[23] != "4" or hit[4] not in ("3", "4") or method[20] != "100":
            raise ValueError(f"invalid buff method {key}")
        durations = [parse_int(m[6]) for m in methods]
        paid = 1 if key == 4036 else index
        resource = 9 if career == 1 else 25 if career == 10 else 8
        amounts = []
        for rank in range(1, 11):
            base = (rank - 1) * 13
            state = parse_int((ranks[base + 15] if method[19] == "-20001" else method[19]) or "0")
            cost = parse_int((method[50] if resource == 25 else ranks[base + (11 if resource == 8 else 12)]) or "0")
            if not state or (rank > 1 and not cost and not ranks[base + 15]):
                break
            amounts.append((0, cost))
            sources = row(205, state)[3].split("*")
            child = row(204, parse_int(sources[0]))
            duration = combat._value(sources[6], 5) if key == 3110 else None
            combat.buffs[key, rank] = register_effect(combat, state, child, duration)
            if key == 4047:
                combat.mana_pulses[state] = parse_int(child[10]), parse_int(child[14])
            elif key == 4068:
                kind, scale = typed_value(child[19], 4)
                if child[3] != "54" or kind != 3:
                    raise ValueError("invalid ice shield")
                combat.shields[state] = parse_int(child[4]), scale
            elif key == 2038:
                stamina = row(204, parse_int(row(205, parse_int(method[22]))[3]))
                combat.free_stamina_percent = parse_int(stamina[16])
        combat.skills[key] = TrialSkill(
            0, parse_int(group[20]), combat._value(group[21], 13), *amounts[0], 0,
            sum(durations[:paid]) * STEP_SECONDS, (sum(durations[:index]) + parse_int(hit[3])) * STEP_SECONDS,
            0, sum(durations) * STEP_SECONDS, resource=resource, higher_ranks=tuple(amounts[1:]))
        combat.requirements[career, key] = combat.requirements[career, starter]
