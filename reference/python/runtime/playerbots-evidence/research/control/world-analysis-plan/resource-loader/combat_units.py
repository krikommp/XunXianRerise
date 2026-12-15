"""Compile supported player method units and their timed hit events from the MB tables."""

from dataclasses import dataclass, field, replace

from combat_effects import StateDispel, register_effect
from skill_runtime import trigger_frames
from method_groups import method_unit
from read_table import parse_float, parse_int, typed_value


@dataclass(frozen=True)
class LinePath:
    reach: float
    speed: float
    interval: int
    radius: float
    limit: int
    selected: bool
    final_radius: float | None
    final_selected: bool
    returns: bool


def unit_hit_frames(unit, hit):
    """Frame triggers belong to method units, not periodic states."""
    return trigger_frames(parse_int(hit[1] or "0"), parse_int(hit[3] or "0"), parse_int(unit[4]))


def line_path(combat, yards, unit, path, limit, final=None):
    from trial_combat import as_f32
    if (unit[3] not in ("2", "4") or path[1] != "1" or parse_int(path[3]) <= 0
            or parse_float(unit[8]) <= 0 or (final and final[1] != "4")
            or any(e[2] != "10001" or e[4] not in ("0", "1") or e[7] != "180"
                   for e in (path, final) if e)):
        raise ValueError(f"unexpected line events on unit {unit[1]}")
    scale = combat.metres_per_yard
    return LinePath(parse_int(yards) * scale, as_f32(parse_float(unit[8])), parse_int(path[3]),
                    parse_int(path[5]) * scale, parse_int(limit), path[4] == "0",
                    parse_int(final[5]) * scale if final else None, bool(final and final[4] == "0"),
                    unit[3] == "4")


@dataclass
class LineShot:
    skill: int
    start: tuple
    direction: tuple
    launched: float
    lucky: bool
    path: LinePath
    spell_percent: int | None = None
    next_step: int = 0
    progress: float = 0
    hits: set = field(default_factory=set)
    boosted: bool = False
    returning: bool = False
    stage: int = 0
    locked_target: tuple[int, int] | None = None
    soldier_actor: int = 0
    soldier_unit: object | None = None


@dataclass(frozen=True)
class UnitHit:
    placement: int
    delays: tuple[int, ...]
    radius: float
    limit: int
    dispel: StateDispel | None = None


@dataclass(frozen=True)
class GroundAim:
    position: tuple[float, float, float]
    navigation: int
    size: float = 0
    generation: int = 0
    health: int = 1


@dataclass
class ActiveUnit:
    skill: int
    spec: UnitHit
    origin: tuple[float, float, float]
    first: float
    target: int
    generation: int
    spell_percent: int | None
    step: int = 0
    critical_branch: int = 0
    lucky: bool = False


GROUND_SKILLS = (5017, 5018, 5019, 5043, 5049, 5078, 4102, 4037, 3061, 4010, 4012, 4078, 3101)


def compile_units(combat):
    from trial_combat import GROUP_TABLE, STEP_SECONDS, TrialSkill, Slow, as_f32

    def row(table, key):
        return combat.manager.table(table).row(key).cells

    def child(event, method, key):
        unit_id = parse_int(event[4])
        unit, event_table = method_unit(combat.manager, unit_id)
        events = [row(event_table, k) for k in typed_value(unit[2], 4)]
        hits = [e for e in events if e[2] == "10001"]
        moving = unit[3] == "2"
        ground = key in GROUND_SKILLS
        if (unit[3] not in ("0", "2") or not hits or len(hits) > parse_int(method[12])
                or (event[7] == "4") != ground or any(e[1] != ("4" if moving else "0")
                    or e[4] != str(int(ground)) or e[5:8] != hits[0][5:8] or e[7] != "180" for e in hits)):
            raise ValueError(f"unsupported child hit geometry {unit_id}")
        speed = as_f32(parse_float(unit[8])) if moving else 0
        # Type 4 fires on disappearance. Its time field is not a second timer.
        delays = (0,) if moving else tuple(sorted(parse_int(e[3]) for e in hits))
        if delays[-1] > parse_int(unit[4]) or moving and (speed <= 0 or unit[22] != "1"):
            raise ValueError(f"unsupported child lifetime {unit_id}")
        purges = [e for e in events if e[2] == "20006" and e[1] == "2" and e[4] == "2" and e[5] in ("2", "3")]
        dispel = None
        if purges:
            purge, = purges
            dispel = StateDispel.on_hit(combat, purge)
        return UnitHit(parse_int(event[7]), delays, parse_int(hits[0][5]) * combat.metres_per_yard,
                       parse_int(method[11]), dispel), speed

    combat.units = {}
    combat.electric_states = {}
    combat.fish_states = {}
    # Index of the damaging method on the ordinary unmodified path.
    profiles = ((2, 2004, 2003, 0), (2, 2032, 2003, 1), (4, 3021, 3005, 0), (4, 3061, 3005, 1),
                (6, 4002, 4001, 2), (6, 4097, 4001, 2), (6, 4010, 4001, 2), (6, 4012, 4001, 3), (7, 5047, 5033, 1),
                (8, 5004, 5005, 2), (8, 5077, 5005, 2), (4, 3090, 3005, 0), (9, 4078, 4071, 2), (10, 3101, 3095, 1), (10, 3113, 3095, 3),
                (10, 3099, 3095, 3), (10, 3121, 3095, 3))
    for career, key, starter, index in profiles:
        table = GROUP_TABLE[key // 1000]
        group = row(table, key)
        ids = typed_value(group[2], 4)
        methods = [row(table + 1, i) for i in ids]
        ranks = row(209, key)
        method = methods[index]
        if group[10] != "2048" or (group[23] == "3") != (key in GROUND_SKILLS):
            raise ValueError(f"unexpected unit target or equipment {key}")

        def events(m, kind):
            return [e for i in typed_value(m[2], 4) if (e := row(table + 2, i))[2] == kind]

        def elapsed(stop):
            return sum(parse_int(m[6]) for m in methods[:stop]) * STEP_SECONDS

        launch, = events(method, "10002")
        spec, speed = child(launch, method, key)
        release = elapsed(index) + parse_int(launch[3]) * STEP_SECONDS
        paid, resource, field, column = next(
            (i, attr, m[f], col) for i, m in enumerate(methods[:index + 1])
            for f, attr, col in ((39, 8, 11), (40, 9, 12), (50, 25, None)) if parse_int(m[f] or "0"))
        cost_at = elapsed(paid if paid == index else paid + 1)
        chance = jump = decision = 0
        alternate = alternate_recovery = None
        branch = spec
        choices = [(i, e) for i, m in enumerate(methods[:index]) for e in events(m, "10006") if e[4] == "8"]
        if choices:
            (i, e), = choices
            choice = ids.index(parse_int(e[7]))
            alt = methods[choice]
            other, = events(alt, "10002")
            branch, other_speed = child(other, alt, key)
            if other_speed != speed or alt[31:35] != method[31:35] or alt[16:21] != method[16:21]:
                raise ValueError(f"unexpected lucky child {key}")
            chance, jump, decision = parse_int(e[5]), 128 | choice, elapsed(i + 1)
            alternate = decision + parse_int(other[3]) * STEP_SECONDS
            alternate_recovery = decision + parse_int(alt[6]) * STEP_SECONDS
        combat.units[key] = spec, branch
        if key in (2032, 4012, 3113, 3121):
            stun = parse_int(method[19])
            state = row(204, parse_int(row(205, stun)[3]))
            if method[20] != "100" or state[3] != "1401":
                raise ValueError(f"unexpected stun {key}")
            combat.stuns[key] = stun, parse_int(state[2])
        amounts = []
        hit_col = 7 if method[31] == "-20001" else 8
        for offset in range(0, 130, 13):
            amount = parse_int(ranks[hit_col + offset] or "0")
            cost = parse_int(ranks[column + offset] or "0") if field == "-20001" else combat._value(field, 33)
            if not cost:
                break
            amounts.append((amount, cost))
            if key == 2004:
                first = parse_int(ranks[15 + offset])
                base = row(205, first)
                for old, new in zip(typed_value(base[14], 4), typed_value(base[15], 4), strict=True):
                    effect = row(204, parse_int(row(205, old)[3]))
                    kind, stat, modifier = typed_value(effect[8], 4)
                    if (kind, stat) != (0, 15):
                        raise ValueError("unexpected electric defense modifier")
                    combat.electric_states[old] = first, new, modifier, parse_int(effect[2])
            if key == 3021:
                state = parse_int(ranks[15 + offset])
                slow, heal = (row(204, n) for n in typed_value(row(205, state)[3], 4))
                combat.fish_states[state] = typed_value(slow[8], 4)[2], parse_int(heal[4]), parse_int(heal[2])
        seals = None
        if key in (3101, 3113, 4078, 3099, 3121):
            gain, = events(method, "20024")
            seals = combat.skills[4071 if key == 4078 else 3095].seals
            if parse_int(gain[5]) != seals.groups[0]:
                raise ValueError(f"unexpected seal {key}")
            seals = replace(seals, gain_steps=(parse_int(gain[3]),) * 2)
            if key in (3099, 3121):
                remove, = events(alt, "20024")
                if remove[5] != "13506":
                    raise ValueError("missing ring seal consumption")
                seals = replace(seals, consume_step=parse_int(remove[3]))
            if key == 4078:
                boosted = methods[index + 1]
                remove, = events(boosted, "20006")
                seals = replace(seals, empowered_percent=parse_int(boosted[34]), empowered_methods=(128 | (index + 1),),
                                consume_step=parse_int(remove[3]), skipped_steps=0)
        combat.skills[key] = TrialSkill(
            combat._value(methods[0][10], 9) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, cost_at, release, speed, elapsed(index + 1), alternate,
            alternate_recovery=alternate_recovery,
            resource=resource, auto_approach=bool(parse_int(group[5]) & 2),
            physical_percent=100 if method[32] == "-100100" else combat._value(method[32], 15),
            spell_percent=100 if method[34] == "-100100" else combat._value(method[34], 16),
            spell_scaling=parse_int(ranks[2] or "100"), higher_ranks=tuple(amounts[1:]),
            jump_chance=chance, jump_method=jump, jump_delay=decision, seals=seals,
            knockdown=parse_int(method[17]) * STEP_SECONDS if method[16] == "1" else 0)
        if key == 4078:
            group_id = parse_int(method[19])
            data = row(204, parse_int(row(205, group_id)[3]))
            kind, stat, modifier = typed_value(data[8], 4)
            if (kind, stat) != (1, 28):
                raise ValueError("unexpected hurricane slow")
            combat.skills[key] = replace(combat.skills[key], slow=Slow(group_id, parse_int(data[2]), modifier))
        combat.requirements[career, key] = combat.requirements[career, starter]


def compile_trajectories(combat):
    from trial_combat import GROUP_TABLE, STEP_SECONDS, TrialSkill, as_f32

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def event(unit, table, kind, phase=None):
        match, = [e for k in typed_value(unit[2], 4) if (e := row(table, k))[2] == kind
                  and (phase is None or e[1] == phase)]
        return match

    for key, index in ((2016, 2), (2019, 1), (4034, 3), (4096, 3)):
        career, base, resource, value, payment = (1, 2015, 9, 7, 12) if key < 3000 else (6, 4001, 8, 8, 11)
        table = GROUP_TABLE[key // 1000]
        group = row(table, key)
        methods = [row(table + 1, k) for k in typed_value(group[2], 4)]
        action = methods[index]
        ranks = row(209, key)
        amounts = []
        for rank in range(1, 11):
            offset = 13 * (rank - 1)
            amounts.append((parse_int(ranks[value+offset]), parse_int(ranks[payment+offset])))
            combat.extra_threat[key, rank] = parse_int(ranks[16+offset] or "0")
        if key == 2016:
            state = parse_int(action[19])
            slow, timer = [row(204, i) for i in typed_value(row(205, state)[3], 4)]
            combat.shot_slow = register_effect(combat, state, slow, parse_int(timer[2]))

        def elapsed(i):
            return sum(parse_int(m[6]) for m in methods[:i])

        paid = elapsed(index) if key != 2016 else elapsed(1)
        speed = chance = jump = 0
        alternate = None
        if key == 2019:
            launch = event(action, table+2, "10002")
            child, event_table = method_unit(combat.manager, parse_int(launch[4]))
            spawn = event(child, event_table, "10002", "4")
            explosion, blast_table = method_unit(combat.manager, parse_int(spawn[4]))
            hit = event(explosion, blast_table, "10001", "0")
            if child[3] != "2" or explosion[3] != "0" or hit[4] != "1":
                raise ValueError("invalid ghost explosion")
            speed = as_f32(parse_float(child[8]))
            release = elapsed(index) + parse_int(launch[3])
            combat.explosion = UnitHit(1, (parse_int(hit[3]),), parse_int(hit[5]) * combat.metres_per_yard,
                                       parse_int(action[11]))
            state = parse_int(action[19])
            combat.stuns[key] = state, parse_int(row(204, parse_int(row(205, state)[3]))[2])
        else:
            decision = event(methods[0 if key == 2016 else 2], table+2, "10006")
            if decision[4] != "8" or decision[7] != methods[index+1][1]:
                raise ValueError(f"unexpected line branch {key}")
            chance, jump = parse_int(decision[5]), 128 | (index+1)
            for lucky, branch in enumerate(methods[index:index+2]):
                launch = event(branch, table+2, "20018" if key == 2016 else "10002")
                unit, event_table = method_unit(combat.manager, parse_int(launch[4]))
                direction = event(branch, table+2, "10010") if key == 2016 else event(unit, event_table, "10010")
                path, last = (event(unit, event_table, "10001", phase) for phase in ("1", "4"))
                combat.line_shots[key, bool(lucky)] = line_path(combat, direction[7], unit, path, branch[11], last)
                if lucky:
                    alternate = (paid + parse_int(launch[3])) * STEP_SECONDS
                else:
                    release = elapsed(index) + parse_int(launch[3])
        combat.skills[key] = TrialSkill(
            parse_int(methods[0][10]) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, paid * STEP_SECONDS, release * STEP_SECONDS, speed,
            elapsed(index+1) * STEP_SECONDS, alternate, auto_approach=True, resource=resource,
            physical_percent=combat._value(action[32], 15), spell_percent=combat._value(action[34], 16),
            spell_scaling=parse_int(ranks[2] or "100"), jump_chance=chance, jump_method=jump,
            jump_delay=paid * STEP_SECONDS, higher_ranks=tuple(amounts[1:]))
        combat.requirements[career, key] = combat.requirements[career, base]
