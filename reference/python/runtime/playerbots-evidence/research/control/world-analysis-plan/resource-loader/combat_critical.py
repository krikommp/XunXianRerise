"""BeHit uses separate rolls for physical damage, spell damage and direct healing."""
from dataclasses import dataclass, field
from secrets import SystemRandom

from combat_effects import modifier, primary_stat
from read_table import parse_int


def npc_chances(fight):
    # NPC combat table 88 stores spell then physical, unlike fight stats 17/18.
    return (5 * int(fight[4] or 0) + int(fight[17] or 0),
            4 * int(fight[6] or 0) + int(fight[16] or 0))


def npc_critical_resist(fight):
    return 4 * int(fight[7] or 0) + int(fight[22] or 0)


@dataclass
class CriticalRoll:
    """Keep the same random samples if transport backpressure retries this impact."""
    samples: dict = field(default_factory=dict)
    landed: bool = False

    def apply(self, combat, value, stat, chance, bonus):
        if stat not in self.samples:
            self.samples[stat] = combat.critical_draw(10000)
        if self.samples[stat] >= chance:
            return value
        self.landed = True
        return value * (15000 + max(0, bonus)) // 10000

    def player(self, combat, value, stat, attrs, gear, states, method, target=None):
        physical = stat == 17
        index = 0 if physical else 2
        base = primary_stat(combat, states, index, attrs.get(index+3, 0) + gear[index]) * (5 if physical else 4)
        return self.resolve(combat, value, stat, base, states, method,
                            target.critical_resist if target is not None else 0,
                            target.effects if target is not None else (), healing=target is None, player=True)

    def resolve(self, combat, value, stat, base, states, method=(0, 0, 0),
                resistance=0, defending=(), *, healing=False, player=False):
        physical = stat == 17
        chance = base
        if not player:
            chance += (5 if physical else 4) * modifier(combat, states, 0, 0 if physical else 2)
        chance += modifier(combat, states, 1, stat) + method[0]
        bonus = modifier(combat, states, 1, stat + 2)
        if not healing:
            chance -= resistance + 4 * modifier(combat, defending, 0, 3)
            chance -= modifier(combat, defending, 1, 21)
            bonus += method[1 if physical else 2] - modifier(combat, defending, 1, 68)
        return self.apply(combat, value, stat, chance, bonus)


@dataclass
class HealingRoll:
    """One healing pulse or bounce owns both samples until its packets are accepted."""
    luck: int | None = None
    critical: CriticalRoll = field(default_factory=CriticalRoll)

    def advance(self):
        self.luck = None
        self.critical = CriticalRoll()


def compile_critical(combat):
    from trial_combat import GROUP_TABLE

    combat.critical_draw = SystemRandom().randrange
    combat.critical_methods = {}
    # Use the executing stage, not the largest modifier in a skill's method list.
    for key in combat.skills:
        if key < 2000:
            continue
        definition = combat.definitions[GROUP_TABLE[key // 1000], key]
        for i, stage in enumerate(definition.methods):
            method = stage.row
            chance = combat._value(method[48], 14)
            physical, spell = (parse_int(method[j] or "0") if j < len(method) else 0 for j in (57, 58))
            if not any((chance, physical, spell)):
                continue
            if key in combat.series:
                branch = i
            elif key in (4077, 5028, 3099):
                branch = 1
            elif key in (3002, 3003, 3118):
                # The lucky methods have no additional roll bonus.
                branch = 0
            else:
                branch = 0
            combat.critical_methods[key, branch] = (chance, physical, spell)
