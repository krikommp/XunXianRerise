"""Fire gourd casts. All timings are method or child-unit logic frames."""
from combat_effects import register_effect
from combat_units import UnitHit, line_path, unit_hit_frames
from read_table import parse_int, parse_float, typed_value

FIRE_SELF = (4008, 4011, 4023, 4027, 4028)
FIRE_AREA = (4023, 4027)
TIGER_SPELLS = (4021, 4024, 4062)
FIRE_ACTIVATE = 23
GOURD_COVER = 6002


def compile_fire(combat):
    from trial_combat import STEP_SECONDS, TrialSkill, as_f32

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def events(method, kind, table=186):
        return [e for k in typed_value(method[2], 4) if (e := row(table, k))[2] == kind]

    def child_hit(launch):
        unit = row(199, parse_int(launch[4]))
        hit, = events(unit, "10001", 200)
        return unit, hit

    def effect(group):
        source = row(205, group)[3].split("*")[0]
        return register_effect(combat, group, row(204, parse_int(source)))

    def chain(first):
        return tuple(effect(group) for group in typed_value(row(205, first)[14], 4))

    def power(raw):
        value = parse_int(raw or "0")
        return -value - 100000 if -101000 < value < -100000 else combat._value(raw, 16)

    combat.fire_layers = {rank: chain(parse_int(state)) for rank, state in enumerate(row(209, 4008)[15::13], 1) if state}
    combat.tiger_layers = chain(6158)
    combat.tiger_power = {}
    combat.fire_effects = {}
    combat.fast_fire = {}
    for key in (4014, 4094, 4008, 4011, 4021, 4023, 4024, 4025, 4026, 4027, 4028, 4029, 4037, 4046, 4062, 4100):
        group = row(184, key)
        ranks = row(209, key)
        ids = typed_value(group[2], 4)
        methods = [row(185, i) for i in ids]

        def elapsed(index):
            return sum(parse_int(m[6]) for m in methods[:index])

        for i, m in enumerate(methods):
            for e in events(m, "10006"):
                if e[4:6] == ("1", "23"):
                    dest = ids.index(parse_int(e[7]))
                    combat.fast_fire[key] = ((elapsed(i) + parse_int(e[3])) * STEP_SECONDS, dest,
                                             (elapsed(dest) - elapsed(i+1)) * STEP_SECONDS)
        if key in (4014, 4094):
            continue
        index = {4008: 2, 4023: 1, 4025: 3, 4026: 1, 4027: 3, 4037: 1, 4100: 4}.get(key, 5 if key in TIGER_SPELLS else 0)
        action = methods[index]
        paid, = [i for i, m in enumerate(methods) if m[39] == "-20001"]
        pay = elapsed(paid + int(paid < index and key not in (4026, 4037, 4100)))
        amounts = []
        for rank, raw in enumerate(ranks[11::13], 1):
            if not raw:
                break
            base = 13 * (rank - 1)
            amounts.append((parse_int(ranks[8+base] or "0"), parse_int(raw)))
            combat.extra_threat[key, rank] = parse_int(ranks[16+base] or "0")
            if key in (4011, 4023, 4024, 4025, 4027, 4028, 4046):
                state = parse_int(ranks[15+base] if action[19] in ("-20001", "0") else action[19])
                combat.fire_effects[key, rank] = effect(state)
        speed = chance = jump = decision = knock = 0
        alt = contact = None
        arc = 180
        end = elapsed(index+1)
        if key in TIGER_SPELLS or key == 4023:
            choice, = events(methods[paid], "10006")
            if choice[4] != "8":
                raise ValueError(f"unexpected fire choice {key}")
            chance = parse_int(choice[5])
            jump = 128 | ids.index(parse_int(choice[7]))
            decision = elapsed(paid+1)
            if key in TIGER_SPELLS:
                combat.tiger_power[key] = tuple(power(m[34]) for m in methods[5:9])
                if combat.tiger_power[key] != tuple(power(m[34]) for m in methods[10:14]):
                    raise ValueError(f"inconsistent fire branch {key}")
        if key in (4008, 4011, 4023, 4026, 4028):
            hit, = events(action, "20024" if key == 4028 else "10001")
            release = elapsed(index) + parse_int(hit[3])
            if key in (4023, 4026):
                area = combat.definitions.player_probes(184, key, combat.metres_per_yard, slot=index)
                combat.player_areas[key] = area
                contact, arc = area.events[0].radius, area.events[0].arc
                release = elapsed(index) + round(area.timing.releases[0] / STEP_SECONDS)
            if key == 4023:
                knock = parse_int(action[17]) * STEP_SECONDS
        elif key == 4062:
            launch, = events(action, "20018")
            _, speed = combat.projectile(action)
            release = elapsed(index) + parse_int(launch[3])
        elif key == 4100:
            detect, = events(methods[3], "10002")
            _, check = child_hit(detect)
            combat.meteor_radius = parse_int(check[5]) * combat.metres_per_yard
            release = elapsed(index)
            combat.meteors = []
            for branch in methods[index:]:
                shots = events(branch, "10002")
                _, hit = child_hit(shots[0])
                times = tuple(parse_int(s[3]) + parse_int(hit[3]) for s in shots)
                combat.meteors.append((UnitHit(2, times, parse_int(hit[5]) * combat.metres_per_yard,
                                               parse_int(branch[11])), power(branch[34])))
        else:
            launch, = events(action, "10002")
            release = elapsed(index) + parse_int(launch[3])
            unit = row(199, parse_int(launch[4]))
            if key in (4024, 4029):
                for lucky, branch in enumerate((action, methods[10]) if key == 4024 else (action,)):
                    shot, = events(branch, "10002")
                    moving = row(199, parse_int(shot[4]))
                    path, last = sorted(events(moving, "10001", 200), key=lambda e: e[1])
                    if path[1] != "1" or last[1] != "4":
                        raise ValueError("unexpected fire trajectory")
                    distance = events(action, "10010")[0][7] if key == 4029 else methods[0][10]
                    combat.line_shots[key, bool(lucky)] = line_path(combat, distance, moving, path, branch[11], last)
            elif key == 4025:
                speed = as_f32(parse_float(unit[8]))
            else:
                _, hit = child_hit(launch)
                delays = unit_hit_frames(unit, hit)
                spec = UnitHit(parse_int(launch[7]), delays, parse_int(hit[5]) * combat.metres_per_yard,
                               parse_int(action[11]))
                combat.units[key] = spec, spec
        if chance:
            alt = release * STEP_SECONDS
        combat.skills[key] = TrialSkill(
            parse_int(methods[0][10]) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, pay * STEP_SECONDS, release * STEP_SECONDS, speed, end * STEP_SECONDS, alt,
            target_shift=combat.definitions[184, key].methods[index].target_shift(),
            auto_approach=bool(parse_int(group[5]) & 2), spell_percent=power(action[34]),
            spell_scaling=parse_int(ranks[2] or "100"), jump_chance=chance, jump_method=jump,
            jump_delay=decision * STEP_SECONDS, contact_reach=contact, contact_arc=arc,
            target_limit=parse_int(action[11] or "1"), knockdown=knock, higher_ranks=tuple(amounts[1:]))
        combat.requirements[5, key] = combat.requirements[5, 4014]
