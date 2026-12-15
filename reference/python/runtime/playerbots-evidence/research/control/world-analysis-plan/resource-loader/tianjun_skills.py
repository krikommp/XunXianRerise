"""Tianjun talismans, healing triggers and timed stat limits."""

from dataclasses import dataclass
from combat_effects import StateDispel, maximum_health, modifier, register_effect
from player_save_codec import read_player_attributes
from equipment_runtime import flat_equipment_attributes
from read_table import parse_int, typed_value

DIRECT_HEALS = (5010, 5022, 5042, 5066)
FRIENDLY_CHARMS = (*DIRECT_HEALS, 5027, 5026, 5055)


@dataclass
class CharmFlight:
    target: int
    generation: int
    at: float
    cast: object


def health_bonus(combat, peer, groups=None):
    groups = peer.timed_buffs if groups is None else groups
    base = 0
    body = None
    if modifier(combat, groups, 1, 4) or modifier(combat, groups, 1, 1):
        save = peer.saved_entry_blob
        attrs = read_player_attributes(save)
        body = attrs[4] + flat_equipment_attributes(combat, save)[1]
        base = 10 * body + attrs.get(12, 0)
    return maximum_health(combat, base, groups, body=body) - base


def compile_charms(combat):
    from trial_combat import TrialSkill, STEP_SECONDS

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def events(m, kind):
        return [e for i in typed_value(m[2], 4) if (e := row(189, i))[2] == kind]

    combat.charms = {}
    combat.longevity = {}
    for key, index, count in ((5010, 3, 10), (5022, 2, 10), (5042, 3, 7), (5027, 0, 6),
                              (5026, 1, 1), (5028, 2, 5), (5055, 0, 3), (5066, 1, 3), (5036, 2, 1)):
        group, ranks = row(187, key), row(209, key)
        ids = typed_value(group[2], 4)
        methods = [row(188, i) for i in ids]
        action = methods[index]
        if key in (5026, 5036):
            purge, = events(action, "20006")
            combat.hit_dispels[key] = StateDispel.on_hit(combat, purge, recipient="0" if key == 5036 else "2")
        # Without 36880, 5042 skips the long channel. 5036 takes the non-talent branch.
        path = [methods[0], methods[2]] if key == 5042 else methods[:1] if key == 5036 else methods[:index]
        frames = sum(parse_int(m[6]) for m in path)
        release = frames * STEP_SECONDS
        contact = speed = chance = branch = stamina = 0
        alternate = None
        if events(action, "20018"):
            delay, speed = combat.projectile(action, event_table=189)
            release += delay
        else:
            hit, = events(action, "10001")
            release += parse_int(hit[3])*STEP_SECONDS
            contact = parse_int(hit[5])*combat.metres_per_yard
        if key in (5010, 5022, 5042):
            roll, = [e for e in events(path[-1], "10006") if e[4] == "8"]
            chance, branch = parse_int(roll[5]), ids.index(parse_int(roll[7]))
            hit, = events(methods[branch], "10001")
            alternate = (frames + parse_int(hit[3]))*STEP_SECONDS
            state = row(204, parse_int(action[19]))
            stamina = parse_int(state[16]) * (-1 if state[12] == "1" else 1)
        amounts = []
        for rank in range(1, count+1):
            offset = (rank-1)*13
            amounts.append((parse_int(ranks[8+offset] or "0"), parse_int(ranks[11+offset])))
            combat.extra_threat[key, rank] = parse_int(ranks[16+offset] or "0")
            if key in (5027, 5036, 5055, 5066):
                state = parse_int(ranks[15+offset])
                children = typed_value(row(205, state)[3], 4)
                child = row(204, children[0])
                combat.charms[key, rank] = register_effect(combat, state, child)
                if key == 5036:
                    pulse = row(204, children[1])
                    combat.statue_pulse = tuple(parse_int(pulse[j]) for j in (10, 13, 14))
                if key == 5055:
                    combat.boost_heal = parse_int(child[13])
                if key == 5066:
                    interval = parse_int(row(204, state+7)[2])
                    for before, after in ((state, state+1), (state+1, state+3), (state+3, state+5)):
                        step = row(204, after)
                        effect = register_effect(combat, after, step) if step[2] != "-2" else None
                        combat.longevity[before] = (effect, interval, parse_int(step[13]), parse_int(step[16]))
        combat.skills[key] = TrialSkill(
            combat._value(methods[0][10], 9)*combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            *amounts[0], 0, frames*STEP_SECONDS, release, speed, (frames+parse_int(action[6]))*STEP_SECONDS,
            alternate, auto_approach=key not in (5036, 5042), spell_percent=combat._value(action[34], 16),
            spell_scaling=parse_int(ranks[2] or "100"), jump_chance=chance, jump_method=0x80 | branch,
            jump_delay=frames*STEP_SECONDS, contact_reach=contact or None, heal_stamina=stamina,
            target_limit=parse_int(action[11]), higher_ranks=tuple(amounts[1:]))
        combat.requirements[7, key] = combat.requirements[7, 5033]


SUPPORT_BANNERS = (5029, 5030, 5031, 5050, 5064, 5072)
BANNERS = (*SUPPORT_BANNERS, 5078)


@dataclass(frozen=True)
class BannerSpec:
    template: int
    name: str
    level: int
    action: int
    duration: int
    interval: float
    radius: float
    limit: int
    effect: object
    heal: int
    shuffle_trigger: int | None


@dataclass
class Banner:
    actor: int
    key: int
    position: tuple
    expires: float
    pulse: float
    action_seed: int
    started: bool = False


@dataclass
class GroundPulse:
    key: int
    point: tuple
    at: float
    interval: float = 0
    remaining: int = 1


def compile_banners(combat):
    from trial_combat import TrialSkill, STEP_SECONDS

    def row(t, k):
        return combat.manager.table(t).row(k).cells

    def event(m, kind, table=189):
        hit, = [e for i in typed_value(m[2], 4) if (e := row(table, i))[2] == kind]
        return hit

    combat.banners = {}
    combat.banner_dispels = []
    # Table 501 row 1074 selects 5068..5071 at 20/20/30/30.
    for threshold, key in zip((20, 40, 70, 100), range(5068, 5072)):
        purge = event(row(188, parse_int(row(187, key)[2])), "20006")
        combat.banner_dispels.append((threshold, StateDispel.on_hit(combat, purge)))
    for key in BANNERS:
        group, ranks = row(187, key), row(209, key)
        start, windup, method = [row(188, i) for i in typed_value(group[2], 4)]
        before = parse_int(start[6]) + parse_int(windup[6])
        if key == 5078:
            particle = event(method, "10002")
            spawn = event(row(199, parse_int(particle[4])), "20014", 200)
            before += parse_int(particle[3])
        else:
            spawn = event(method, "20014")
        npc = row(82, parse_int(spawn[5]))
        category = row(306, parse_int(spawn[4]))
        combat.summon_profiles[parse_int(spawn[5])] = (parse_int(spawn[4]), None)
        ai = row(500, parse_int(npc[5]))
        _, action = typed_value(ai[5], 4)
        pulse = row(188, parse_int(row(187, action)[2]))
        heal = 0
        effect = None
        power = damage = 0
        if key in (5030, 5078):
            child = event(pulse, "10002")
            bank = 226 if key == 5030 else 199
            wave = event(row(bank, parse_int(child[4])), "10001", bank+1)
        else:
            wave = event(pulse, "10001")
        if key == 5078:
            damage, power = parse_int(pulse[33]), parse_int(pulse[34])
        else:
            state = parse_int(pulse[19])
            buff = row(204, parse_int(row(205, state)[3]))
            effect = register_effect(combat, state, buff)
            heal = parse_int(buff[13] or "0")
        if wave[1] != "1" or not parse_int(wave[3]):
            raise ValueError("invalid repeating banner")
        combat.banners[key] = BannerSpec(
            parse_int(npc[1]), npc[0], parse_int(row(88, parse_int(npc[4]))[1]), action, parse_int(category[7]),
            parse_int(wave[3]) * STEP_SECONDS, parse_int(wave[5])*combat.metres_per_yard, parse_int(pulse[11]),
            effect, heal, parse_int(wave[0]) if wave[4] == "10" else None)
        combat.skills[key] = TrialSkill(
            parse_int(start[10] or "0")*combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
            damage, parse_int(ranks[11]), 0, (0 if key == 5078 else before)*STEP_SECONDS,
            (before+parse_int(spawn[3]))*STEP_SECONDS, 0, sum(parse_int(m[6]) for m in (start, windup, method))*STEP_SECONDS,
            auto_approach=key == 5078, spell_percent=power, spell_scaling=100)
        combat.requirements[7, key] = combat.requirements[7, 5033]

    group, ranks = row(187, 5049), row(209, 5049)
    start, method = [row(188, i) for i in typed_value(group[2], 4)]
    flight = event(method, "10002")
    second = event(row(199, parse_int(flight[4])), "10002", 200)
    hit = event(row(199, parse_int(second[4])), "10001", 200)
    combat.bolt_delay = (parse_int(second[3])+parse_int(hit[3]))*STEP_SECONDS
    amounts = []
    for rank in range(1, 6):
        base = (rank-1)*13
        amounts.append((parse_int(ranks[8+base]), parse_int(ranks[11+base])))
        state = parse_int(ranks[15+base])
        combat.charms[5049, rank] = register_effect(combat, state, row(204, parse_int(row(205, state)[3])))
    ready = parse_int(start[6])
    combat.skills[5049] = TrialSkill(
        parse_int(start[10])*combat.metres_per_yard, parse_int(group[20]), combat._value(group[21], 13),
        *amounts[0], 0, ready*STEP_SECONDS, (ready+parse_int(flight[3]))*STEP_SECONDS, 0,
        (ready+parse_int(method[6]))*STEP_SECONDS, auto_approach=True, spell_percent=parse_int(method[34]),
        spell_scaling=parse_int(ranks[2]), target_limit=parse_int(method[11]),
        contact_reach=parse_int(hit[5])*combat.metres_per_yard, higher_ranks=tuple(amounts[1:]))
    combat.requirements[7, 5049] = combat.requirements[7, 5033]
