"""Three-stage profession attacks with independent delivery and state events."""

from dataclasses import dataclass
from combat_effects import register_effect
from method_groups import method_unit
from read_table import parse_int, parse_float, typed_value

PROFILES = ((1, 2045, 2015), (4, 3069, 3005), (5, 4044, 4014), (6, 4045, 4001),
            (7, 5053, 5033), (8, 5054, 5005), (9, 4079, 4071))


@dataclass(frozen=True)
class Stage:
    release: float
    delay: float
    speed: float
    radius: float
    limit: int
    physical: int
    spell: int
    spell_base: int
    state: int
    knockdown: float
    height: int
    extra_threat: bool
    at_target: bool


@dataclass(frozen=True)
class StageRelease:
    skill: int
    stage: int
    target: int
    generation: int
    position: tuple
    at: float


def compile_series(combat):
    from trial_combat import GROUP_TABLE, STEP_SECONDS, TrialSkill, DamageState, as_f32

    def row(table, key):
        return combat.manager.table(table).row(key).cells

    def child_geometry(unit_id):
        unit, event_table = method_unit(combat.manager, unit_id)
        moving = unit[3] == "2"
        speed = as_f32(parse_float(unit[8])) if moving else 0
        if moving and speed <= 0:
            raise ValueError("invalid series projectile speed")
        hit, = [e for i in typed_value(unit[2], 4) if (e := row(event_table, i))[1] == ("4" if moving else "0")
                and e[2] in ("10001", "10002")]
        if hit[2] == "10002":
            delay, radius, second_speed = child_geometry(parse_int(hit[4]))
            if second_speed:
                raise ValueError("multiple moving children")
            return delay, radius, speed
        return (0 if moving else parse_int(hit[3]) * STEP_SECONDS,
                parse_int(hit[5]) * combat.metres_per_yard, speed)

    def percent(raw):
        value = parse_int(raw or "0")
        return -value - 100000 if value <= -100000 else value

    combat.series = {}
    combat.series_control = set()
    for career, key, base in PROFILES:
        table = GROUP_TABLE[key // 1000]
        group, ranks = row(table, key), row(209, key)
        start, *methods = [row(table + 1, i) for i in typed_value(group[2], 4)]
        resource, field, column = (9, 40, 12) if career == 1 else (8, 39, 11)
        if (len(methods) != 3 or start[field] != "-20001" or group[6] != "72" or group[10] != "2048"
                or group[21] != "-100300"):
            raise ValueError(f"unexpected series profile {key}")
        elapsed = parse_int(start[6])
        stages = []
        for method in methods:
            event, = [e for i in typed_value(method[2], 4) if (e := row(table + 2, i))[2]
                      in ("10001", "10002", "20018")]
            radius = speed = delay = 0
            release = (elapsed + parse_int(event[3])) * STEP_SECONDS
            if event[2] == "20018":
                total, speed = combat.projectile(method, event_table=table + 2)
                release = elapsed * STEP_SECONDS + total
            elif event[2] == "10002":
                delay, radius, speed = child_geometry(parse_int(event[4]))
            else:
                radius = parse_int(event[5]) * combat.metres_per_yard
            state = parse_int(method[19] or "0")
            if state:
                info = row(205, state)
                effects = [row(204, i) for i in typed_value(info[3], 4) if i > 0]
                duration = max(parse_int(e[2]) for e in effects)
                child = effects[0]
                if method[20] != "100" or duration <= 0:
                    raise ValueError("invalid series effect")
                if state in (9107, 8109):
                    kind, scaling = typed_value(child[19], 4)
                    combat.damage_states[key, 0] = (DamageState(
                        state, duration, parse_int(child[10]), -parse_int(child[13]), kind, scaling, 0),)
                else:
                    register_effect(combat, state, child, duration)
                    if info[4] in ("1", "2"):
                        combat.series_control.add(state)
            down = parse_int(method[18] if method[16] == "5" else method[17] or "0")
            stages.append(Stage(release, delay, speed, radius, parse_int(method[11]),
                                percent(method[32]), percent(method[34]),
                                parse_int(method[33]) if method[33] not in ("", "-20001") else 0,
                                state, down * STEP_SECONDS, parse_int(method[17]) if method[16] == "5" else 0,
                                method[45] == "-20001", event[2] == "10002" and event[7] in ("2", "4")))
            elapsed += parse_int(method[6])
        combat.series[key] = tuple(stages)
        amounts = [(parse_int(ranks[i + 7] or ranks[i + 8]), parse_int(ranks[i + column])) for i in (0, 13, 26)]
        for rank in (1, 2, 3):
            combat.extra_threat[key, rank] = parse_int(ranks[16 + 13 * (rank - 1)])
        combat.skills[key] = TrialSkill(
            parse_int(start[10]) * combat.metres_per_yard, parse_int(group[20]), percent(group[21]),
            *amounts[0], 0, 0, stages[0].release, 0, repeat_delay=elapsed * STEP_SECONDS,
            auto_approach=bool(parse_int(group[5]) & 2), resource=resource,
            physical_percent=max(s.physical for s in stages), spell_percent=max(s.spell for s in stages),
            spell_scaling=parse_int(ranks[2] or "100"), higher_ranks=tuple(amounts[1:]))
        combat.requirements[career, key] = combat.requirements[career, base]
