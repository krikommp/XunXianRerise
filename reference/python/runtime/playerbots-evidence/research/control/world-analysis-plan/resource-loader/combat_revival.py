"""Skill-based resurrection of a fallen player in the same scene."""

from dataclasses import dataclass
from read_table import parse_int, typed_value

REVIVE_SKILLS = (3035, 3025, 5023, 5024, 5012)


@dataclass(frozen=True)
class RevivalOffer:
    caster: int
    position: tuple
    navigation: int
    health_percent: int = 0


def compile_revival(combat):
    from trial_combat import GROUP_TABLE, STEP_SECONDS, TrialSkill

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    combat.peace_only = set()
    for career, key, base in ((4, 3035, 3005), (4, 3025, 3005), (7, 5023, 5033), (7, 5024, 5033), (8, 5012, 5005)):
        table = GROUP_TABLE[key // 1000]
        group = row(table, key)
        start, chant, end = [row(table + 1, i) for i in typed_value(group[2], 4)]
        event, = [e for i in typed_value(end[2], 4) if (e := row(table + 2, i))[2] == "20002"]
        if (event[4:6] != ("100", "20") or end[39] != "-20001" or group[10] != "2048"
                or group[23] != "5"):
            raise ValueError(f"unexpected revival {key}")
        if group[24] == "1":
            combat.peace_only.add(key)
        prior = parse_int(start[6]) + parse_int(chant[6])
        combat.skills[key] = TrialSkill(
            parse_int(start[10]) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            0, parse_int(row(209, key)[11]), 0, prior * STEP_SECONDS, (prior + parse_int(event[3])) * STEP_SECONDS,
            0, repeat_delay=(prior + parse_int(end[6])) * STEP_SECONDS,
            auto_approach=bool(parse_int(group[5]) & 2), contact_reach=parse_int(end[10]) * combat.metres_per_yard)
        combat.requirements[career, key] = combat.requirements[career, base]
