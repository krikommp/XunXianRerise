"""Qimen state branches, healing and summoned ally actions."""

from dataclasses import dataclass
from combat_units import line_path
from combat_effects import AttributeStack, CombatEffect, StateDispel, blocks_cast, register_effect, trait_excludes_skill
from method_groups import method_unit
from read_table import parse_float, parse_int, typed_value

GUIDE = 3033
DIVINATION = 3034
SOLDIER_HEAL = 3029
FAST_SUMMON = 3054
DIVINATION_FAMILY = 2021
CLEANSE_SOLDIER = 3065
SOLDIER_BUFFS = (3063, 3064, CLEANSE_SOLDIER)
DETONATE = 3076
KING_STRIKE = 3123
WATER_ORB = 3022
ESCAPE = 3026
HOOK = 3003
SERPENT = 3083


@dataclass(frozen=True)
class OrbSpec:
    template: int
    name: str
    level: int
    duration: int
    action: int
    interval: float
    radius: float
    limit: int
    effects: tuple


@dataclass
class WaterOrb:
    actor: int
    position: tuple
    expires: float
    pulse: float
    started: bool = False


@dataclass(frozen=True)
class SoldierOrder:
    action: int
    delay: float
    duration: float
    radius: float
    limit: int
    physical_base: int
    physical_percent: int
    spell_base: int
    spell_percent: int
    scaling: int


def fish_marked(combat, target, now):
    return (126 in target.effects or 13140 in target.effects
            or any(g in combat.fish_states for g in target.effects)
            or any(k == 3090 and c.until > now for (k, _), c in target.cycles.items()))


def can_order(session, key, combat, now):
    if key not in (DETONATE, KING_STRIKE):
        return True
    pet = session.soldier
    return bool(pet and pet.health and pet.expires > now and pet.order is None
                and (key == DETONATE or pet.summon_key == 3092) and not blocks_cast(combat, pet.effects, now)
                and not trait_excludes_skill(combat, pet.effects, combat.soldier_orders[key].action, now))


@dataclass(frozen=True)
class SoldierSkill:
    key: int
    cooldown_group: int
    cooldown: int
    reach: float
    duration: float
    pulses: tuple[float, ...]
    radius: float
    arc: int
    limit: int
    area: bool
    physical_base: int
    physical_percent: int
    spell_base: int
    spell_percent: int
    threat: int
    status: AttributeStack | CombatEffect | None
    height: int
    down: float
    scaling: int = 100


def compile_soldier_skills(combat):
    from trial_combat import STEP_SECONDS

    def row(table, key):
        return combat.manager.table(table).row(key).cells

    combat.soldier_bars = {}
    combat.soldier_skills = {}
    for kind, fight in combat.summon_profiles.values():
        if not fight:
            continue
        bar = row(1351, fight)
        keys = tuple(typed_value(bar[3], 4)) if bar[3] else ()
        combat.soldier_bars[fight] = parse_int(bar[2]), keys
        for key in keys:
            definition = combat.definitions[196, key]
            group, methods = definition.group, definition.methods
            method, events = methods[-1].row, methods[-1].events
            delay = sum(m.frames for m in methods[:-1])
            shots = [e for e in events if e[2] == "10002"]
            if shots:
                projectile = row(226, parse_int(shots[0][4]))
                checks = [row(227, i) for i in typed_value(projectile[2], 4)]
                hit, = [e for e in checks if e[1:3] == ("1", "10001")]
                final = next((e for e in checks if e[1:3] == ("4", "10001")), None)
                aim, = [e for e in events if e[2] == "10010"]
                if any(e[4] != projectile[1] for e in shots):
                    raise ValueError(f"mixed summon projectiles {key}")
                combat.line_shots[key, False] = line_path(combat, aim[7], projectile, hit, method[11], final)
                pulses = tuple((delay + parse_int(e[3])) * STEP_SECONDS for e in shots)
            else:
                hit, = [e for e in events if e[2] == "10001"]
                pulses = ((delay + parse_int(hit[3])) * STEP_SECONDS,)
            status = None
            state = parse_int(method[19] or "0")
            if state:
                if key == 7268:  # The gateway also applies its independent threat trigger.
                    from combat_effects import taunt_child
                    status = register_effect(combat, state, taunt_child(combat.manager, state))
                else:
                    status = AttributeStack.read(combat.manager, state)
            launch = method[16] == "5"
            combat.soldier_skills[key] = SoldierSkill(
                key, parse_int(group[20]), parse_int(group[21]),
                parse_int(methods[0].row[10]) * combat.metres_per_yard, (delay + methods[-1].frames) * STEP_SECONDS,
                pulses, parse_int(hit[5]) * combat.metres_per_yard, parse_int(hit[7]),
                parse_int(method[11]), hit[4] == "1" and not shots,
                *(parse_int(method[i] or "0") for i in (31, 32, 33, 34, 45)), status,
                parse_int(method[17]) if launch else 0, parse_int(method[18]) * STEP_SECONDS if launch else 0)


def compile_qimen(combat):
    combat.line_shots = {}
    compile_soldier_skills(combat)
    from trial_combat import STEP_SECONDS, SUMMON_SKILLS, SUMMON_SKILL, TrialSkill, Regeneration, as_f32

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def event(method, kind, table=195):
        result, = [e for k in typed_value(method[2], 4) if (e := row(table, k))[2] == kind]
        return result

    def methods(key):
        return [row(194, k) for k in typed_value(row(193, key)[2], 4)]

    combat.fast_summons = {}
    for key in SUMMON_SKILLS:
        check, chant, summon = methods(key)
        jump = event(check, "10006")
        if jump[3:8] != ("0", "1", "13001", "0", summon[1]):
            raise ValueError("unsupported summon shortcut")
        combat.fast_summons[key] = parse_int(chant[6]) * STEP_SECONDS

    combat.double_heals = {}
    for key, count in ((GUIDE, 10), (DIVINATION, 10), (SOLDIER_HEAL, 9), (FAST_SUMMON, 1)):
        group, ranks = row(193, key), row(209, key)
        stages = methods(key)
        start = stages[0]
        action = stages[int(key != FAST_SUMMON)]
        hit = event(action, "10001")
        if group[10] != "2048" or (start if key == GUIDE else action)[39] != "-20001":
            raise ValueError(f"unexpected Qimen cost or equipment {key}")
        amounts = [(parse_int(ranks[i + 8] or "0"), parse_int(ranks[i + 11])) for i in range(0, 13 * count, 13)]
        prior = 0 if action is start else parse_int(start[6])
        recovery = prior + parse_int(action[6])
        if key in (GUIDE, DIVINATION, FAST_SUMMON):
            recovery += parse_int(stages[-1][6])
        if key in (GUIDE, SOLDIER_HEAL):
            enhanced = stages[2]
            jump = event(start, "10006")
            if (jump[5:8] != ("100036", "0", enhanced[1]) or action[33] != "-20001"
                    or event(enhanced, "10001")[3:8] != hit[3:8]):
                raise ValueError("unsupported healing branch")
            combat.double_heals[key] = parse_int(enhanced[34])
        if key == GUIDE:
            group_id = parse_int(action[19])
            base, timer = typed_value(row(205, group_id)[3], 4)
            combat.guide_effect = register_effect(combat, group_id, row(204, base), combat._value(str(timer), 5))
        elif key == DIVINATION:
            for rank in range(1, count + 1):
                state = parse_int(ranks[15 + (rank - 1) * 13])
                info = row(205, state)
                base, timer, _ = typed_value(info[3], 4)
                child = row(204, base)
                duration = parse_int(row(204, combat._value(str(timer), 5))[2])
                effect = register_effect(combat, state, child, duration)
                kind, scaling = typed_value(child[19], 4)
                regen = Regeneration(state, effect.family, parse_int(info[7]), duration,
                                     parse_int(child[10]), parse_int(child[13]), scaling)
                if kind != 1 or effect.family != DIVINATION_FAMILY or duration % regen.interval:
                    raise ValueError("unsupported Qimen regeneration")
                combat.regeneration[key, rank] = regen
        elif key == FAST_SUMMON:
            state = parse_int(action[19])
            combat.fast_effect = register_effect(combat, state, row(204, parse_int(row(205, state)[3])))
        else:
            combat.hit_dispels[key] = StateDispel.on_hit(combat, event(action, "20006"))
        combat.skills[key] = TrialSkill(
            combat._value(start[10], 9) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, (0 if key == GUIDE else prior) * STEP_SECONDS,
            (prior + parse_int(hit[3])) * STEP_SECONDS, 0, repeat_delay=recovery * STEP_SECONDS,
            auto_approach=key in (GUIDE, DIVINATION), contact_reach=parse_int(hit[5]) * combat.metres_per_yard,
            spell_percent=combat._value(action[34], 16), spell_scaling=parse_int(ranks[2] or "100"),
            higher_ranks=tuple(amounts[1:]))
        combat.requirements[4, key] = combat.requirements[4, SUMMON_SKILL]

    combat.soldier_buffs = {}
    for key in SOLDIER_BUFFS:
        check, create, enhance, finish = methods(key)
        group, ranks = row(193, key), row(209, key)
        jump = event(check, "10006")
        summon = event(create, "20014")
        hit = event(enhance, "10001")
        if (jump[4:8] != ("1", "100101", "0", enhance[1]) or create[19:21] != enhance[19:21]
                or create[39] != enhance[39] or create[39] != "-20001" or enhance[20] != "100"
                or event(create, "10001")[3:8] != hit[3:8] or create[6] != enhance[6]
                or create[22:24] != ("31533", "100") or summon[4] != "20"):
            raise ValueError(f"unexpected summon enhancement {key}")
        state = parse_int(enhance[19])
        children = [row(204, i) for i in typed_value(row(205, state)[3], 4)]
        child, = [r for r in children if parse_int(r[2]) > 0]
        immune = ()
        if key == CLEANSE_SOLDIER:
            combat.hit_dispels[key] = StateDispel.on_hit(combat, event(enhance, "20006"))
            immune = tuple(parse_int(r[3]) - 60 for r in children if r[3])
        prior = parse_int(check[6])
        effect = register_effect(combat, state, child, immune_categories=immune)
        combat.soldier_buffs[key] = effect, (prior + parse_int(summon[3])) * STEP_SECONDS
        combat.skills[key] = TrialSkill(
            parse_int(hit[5]) * combat.metres_per_yard, parse_int(group[20]), parse_int(group[21]),
            0, parse_int(ranks[11]), 0, prior * STEP_SECONDS, (prior + parse_int(hit[3])) * STEP_SECONDS, 0,
            repeat_delay=(prior + parse_int(create[6]) + parse_int(finish[6])) * STEP_SECONDS)
        combat.requirements[4, key] = combat.requirements[4, SUMMON_SKILL]

    combat.soldier_orders = {}
    for key, child_key in ((DETONATE, 3077), (KING_STRIKE, 3125)):
        group = row(193, key)
        order = methods(key)
        cmd = event(order[0], "20012")
        child, = methods(child_key)
        blast = event(child, "10002")
        hit = event(row(199, parse_int(blast[4])), "10001", 200)
        radius = parse_int(hit[5]) * combat.metres_per_yard
        if key == DETONATE:
            if cmd[4:6] != ("80", "80") or event(child, "20001")[3] != blast[3] or child[16] != "1":
                raise ValueError("unexpected sacrifice event")
            stun = parse_int(child[19])
            info = row(204, parse_int(row(205, stun)[3]))
            if info[3] != "1401":
                raise ValueError("unexpected detonation stun")
            combat.stuns[key] = stun, parse_int(info[2])
        else:
            if group[12] != "13137" or cmd[5] != str(child_key) or event(child, "10007")[4] != "6":
                raise ValueError("unexpected king command")
            combat.king_move = (parse_int(event(child, "10007")[3]) * STEP_SECONDS,
                                parse_int(event(child, "10010")[7]) * combat.metres_per_yard)
            combat.extra_threat[key, 1] = parse_int(order[0][45])
        combat.soldier_orders[key] = SoldierOrder(
            child_key, (parse_int(blast[3]) + parse_int(hit[3])) * STEP_SECONDS,
            parse_int(child[6]) * STEP_SECONDS, radius, parse_int(child[11]), parse_int(child[31]),
            combat._value(child[32], 15), parse_int(child[33] or "0"), parse_int(child[34] or "0"),
            parse_int(row(209, child_key)[2]) if key == DETONATE else 100)
        combat.skills[key] = TrialSkill(
            parse_int(order[0][10]) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            0, parse_int(row(209, key)[11]), 0, 0, parse_int(cmd[3]) * STEP_SECONDS, 0,
            repeat_delay=sum(parse_int(m[6]) for m in order) * STEP_SECONDS, auto_approach=key == KING_STRIKE,
            knockdown=parse_int(child[17]) * STEP_SECONDS if key == DETONATE else 0)
        combat.requirements[4, key] = combat.requirements[4, SUMMON_SKILL]

    # Type 33 is independent of the three mutually exclusive soldier types.
    summon, = methods(WATER_ORB)
    spawn = event(summon, "20014")
    category = row(306, parse_int(spawn[4]))
    combat.summon_profiles[parse_int(spawn[5])] = (parse_int(spawn[4]), None)
    npc = row(82, parse_int(spawn[5]))
    ai = row(500, parse_int(npc[5]))
    weight, action = typed_value(ai[5], 4)
    pulse, = methods(action)
    child = row(199, parse_int(event(pulse, "10002")[4]))
    wave = event(child, "10001", 200)
    if (spawn[4] != "33" or weight != 100 or category[12] != "1" or wave[1] != "1"
            or parse_int(wave[3]) <= 0 or pulse[20] != "100" or pulse[23] != "100"):
        raise ValueError("unsupported Qimen water orb")
    debuffs = []
    for state in (parse_int(pulse[19]), parse_int(pulse[22])):
        child_state = row(204, parse_int(row(205, state)[3]))
        debuffs.append(register_effect(combat, state, child_state))
    combat.orb = OrbSpec(parse_int(npc[1]), npc[0], parse_int(row(88, parse_int(npc[4]))[1]),
                         parse_int(category[7]), action, parse_int(wave[3]) * STEP_SECONDS,
                         parse_int(wave[5]) * combat.metres_per_yard, parse_int(summon[11]), tuple(debuffs))
    group = row(193, WATER_ORB)
    combat.skills[WATER_ORB] = TrialSkill(
        0, parse_int(group[20]), combat._value(group[21], 13), 0, parse_int(row(209, WATER_ORB)[11]),
        0, 0, parse_int(spawn[3]) * STEP_SECONDS, 0, repeat_delay=parse_int(summon[6]) * STEP_SECONDS)
    combat.requirements[4, WATER_ORB] = combat.requirements[4, SUMMON_SKILL]

    for key, count in ((HOOK, 10), (SERPENT, 6)):
        actions, group, ranks = methods(key), row(193, key), row(209, key)
        first = actions[0]
        roll = event(actions[1], "10006")
        index, alt = (2, 3) if key == HOOK else (3, 6)
        prior = sum(parse_int(m[6]) for m in actions[:index])
        release = []
        for which in (index, alt):
            action = actions[which]
            launch = event(action, "10002")
            release.append((prior + parse_int(launch[3])) * STEP_SECONDS)
            unit_id = parse_int(launch[4])
            child, event_table = method_unit(combat.manager, unit_id)
            speed = parse_float(child[8])
            if child[3] != "2" or speed <= 0:
                raise ValueError("unexpected Qimen projectile")
            if key == HOOK:
                checks = [e for i in typed_value(child[2], 4) if (e := row(event_table, i))[2] == "10001"]
                path, = [h for h in checks if h[1] == "1"]
                end, = [h for h in checks if h[1] == "4"]
                combat.line_shots[HOOK, which == alt] = line_path(
                    combat, event(action, "10010")[7], child, path, action[11], end)
            elif which == index:
                strong = actions[index + 1]
                combat.serpent_percent = combat._value(strong[32], 15), combat._value(strong[34], 16)
                combat.serpent_states = {}
                for rank in range(1, count + 1):
                    state = parse_int(ranks[15 + 13 * (rank - 1)])
                    combat.serpent_states[rank] = register_effect(combat, state, row(204, parse_int(row(205, state)[3])))
        if actions[1][39] != "-20001" or roll[4] != "8":
            raise ValueError("unexpected Qimen roll")
        amounts = [(parse_int(ranks[i + 7]), parse_int(ranks[i + 11])) for i in range(0, count * 13, 13)]
        decision = (parse_int(first[6]) + parse_int(actions[1][6])) * STEP_SECONDS
        combat.skills[key] = TrialSkill(
            parse_int(first[10]) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, decision, release[0], as_f32(speed),
            repeat_delay=(prior + parse_int(actions[index][6]) + parse_int(actions[-1][6])) * STEP_SECONDS,
            alternate_release_delay=release[1], auto_approach=True,
            physical_percent=combat._value(actions[index][32], 15),
            spell_percent=combat._value(actions[index][34], 16), spell_scaling=parse_int(ranks[2] or "100"),
            jump_chance=parse_int(roll[5]), jump_method=0x80 | (alt if key == HOOK else alt - 1),
            jump_delay=decision, higher_ranks=tuple(amounts[1:]))
        combat.requirements[4, key] = combat.requirements[4, SUMMON_SKILL]

    escape, = methods(ESCAPE)
    group = row(193, ESCAPE)
    threat = event(escape, "20008")
    shield = event(escape, "20024")
    move = event(escape, "20026")
    cleanse, = [e for i in typed_value(escape[2], 4) if (e := row(195, i))[1:3] == ("0", "20006")]
    if (parse_int(cleanse[3] or "0") or threat[4:6] != ("2", "1") or shield[5] != "20003" or shield[3] != threat[3]
            or move[4:6] != ("0", "1") or escape[39] != "-20001"):
        raise ValueError("unexpected wood escape")
    combat.escape = parse_int(threat[3]) * STEP_SECONDS, parse_int(threat[6])
    combat.skills[ESCAPE] = TrialSkill(
        parse_int(escape[10]) * combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
        0, parse_int(row(209, ESCAPE)[11]), 0, 0, parse_int(move[3]) * STEP_SECONDS, 0,
        repeat_delay=parse_int(escape[6]) * STEP_SECONDS)
    combat.requirements[4, ESCAPE] = combat.requirements[4, SUMMON_SKILL]
