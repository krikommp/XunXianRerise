"""The captured novice crystal combat and quest-loot path."""

from dataclasses import dataclass, field, replace
import math
import rust_combat_state as rules
import secrets
import struct

from gateway_world_entry import encode_player_attribute, encode_scene_ui, encode_skill_start, world_heading
from combat_revival import REVIVE_SKILLS, compile_revival
from combat_series import compile_series
from ranged_skills import compile_ranged
from combat_buffs import BUFF_METHODS, compile_buffs
from combat_effects import StateCounter, MethodDispels, MethodState, ShieldBalance, StateDispel, TimedShield, adjusted_mana_cost, cast_state_groups, damage_channels, extra_hits, incoming_bonus, live_effects, maximum_health, modifier, npc_resistances, player_physical_power, primary_rate_delta, primary_stat, register_effect, resists_effect, spell_resistance, state_duration, state_recovery, trait_values
from skill_runtime import DamagePart, GroundMotion, HitPosture, SkillHit, TargetShift, as_f32, method_jump_distance, method_random, select_targets, travel_delay
from method_groups import GROUP_TABLES, METHOD_GROUP_INPUTS, METHOD_UNIT_INPUTS
from skill_catalog import SkillCatalog, projectile_trigger
from ride_skills import compile_ride_skills, ride_rejection
from combat_critical import CriticalRoll, compile_critical, npc_chances, npc_critical_resist
from soul_skills import SOUL_SELF, SOUL_CHARMS, SOUL_REQUIRED, compile_soul
from tianjun_skills import DIRECT_HEALS, FRIENDLY_CHARMS, SUPPORT_BANNERS, compile_banners, compile_charms
from mirror_skills import MIRROR_SELF, MIRROR_AREA, compile_mirror
from wind_skills import WIND_SELF, compile_wind
from scroll_skills import SCROLL_SELF, compile_scroll
from fire_skills import FIRE_SELF, FIRE_AREA, compile_fire
from combat_units import compile_units, compile_trajectories
from ring_skills import RING_AREA, RING_HEALS, compile_rings
from qimen_skills import ESCAPE, WATER_ORB, DETONATE, SOLDIER_BUFFS, DIVINATION, GUIDE, FAST_SUMMON, SOLDIER_HEAL, compile_qimen
from warrior_skills import WARRIOR_SELF, compile_warriors
from equipment_runtime import flat_equipment_attributes, _eligible
from field_combat import FOX_SENTRY_TEMPLATES, MONEY, DropTables, FightTransition, SelfState, Sentry, npc_spell_power
from item_use_runtime import MAIN_BAG, GiftInventory
from player_save_codec import (
    read_player_attributes, read_player_inventory, read_player_items, read_player_quest_status,
    read_player_quest_units, read_player_skills, update_player_attribute, update_player_attributes, update_quest_progress,
)
from read_table import parse_float, parse_int, typed_value
from starter_inventory import CAREER_TABLE, EQUIPMENT_SLOTS, ITEM_TABLE, configured_item_ids
from resident_world_clock import LOGIC_STEP_MS


TRIAL_COMBAT_TABLES = (23, 30, 33, 83, 84, 85, 104, 301, 304, *sorted(METHOD_GROUP_INPUTS), *METHOD_UNIT_INPUTS,
                       203, 204, 205, 206, 208, 209, 306, 500, 1351)
TRIAL_QUEST = 2401
SWORD_SKILL = 3007
FURY_SKILL = 2035
GUARD_SKILL = 15
DODGE_SKILL = 42
CHARGE_SKILL = 3006
FROST_SKILL = 3008
RESONANCE_SKILL = 3016
BURST_SKILL = 3018
SHADOW_SKILL = 3051
VIGOUR_SKILL = 3098
RUSH_SKILLS = (3049, 3117)
ARRAY_SKILL = 3020
DASH_SKILL = 3122
SWORD_SPENDERS = (BURST_SKILL, SHADOW_SKILL, *RUSH_SKILLS, ARRAY_SKILL, 3048, 3011, 3012, 3014, 3017, 3019, 3068, 3089)
ROOT_SKILL = 3059
SUMMON_SKILL = 3023
SUMMON_SKILLS = (SUMMON_SKILL, 3086, 3093, 3092)
DISMISS_SKILL = 3052
COMMAND_SKILL = 3005
SELF_SKILLS = (*SOUL_SELF, *SUPPORT_BANNERS, 5036, *MIRROR_SELF, *WIND_SELF, 3102, *SCROLL_SELF, *FIRE_SELF, *BUFF_METHODS, RING_AREA, ESCAPE, WATER_ORB, DETONATE, *SOLDIER_BUFFS, FAST_SUMMON, *WARRIOR_SELF, FURY_SKILL, GUARD_SKILL, *SUMMON_SKILLS, DISMISS_SKILL, DODGE_SKILL, CHARGE_SKILL, RESONANCE_SKILL,
               SHADOW_SKILL, VIGOUR_SKILL, ARRAY_SKILL, 3014, 3089)
HEAL_SKILL = 5020
GOURD_HEAL = 4030
REGEN_SKILLS = (5003, 5021, DIVINATION)
HEAL_SKILLS = (3017, *SOUL_CHARMS, *FRIENDLY_CHARMS, 4038, *RING_HEALS, *REVIVE_SKILLS, GUIDE, SOLDIER_HEAL, HEAL_SKILL, 5002, GOURD_HEAL, *REGEN_SKILLS)
LOOT_SKILL = 18
MELEE_BASICS = (2001, 3001)
RANGED_BASICS = (4007, 5001)
BASIC_SKILLS = MELEE_BASICS + RANGED_BASICS
# Method, event and group tables occupy consecutive triples.
GROUP_TABLE = {0: 181, 2: 190, 3: 193, 4: 184, 5: 187}
STRIKES = (2003, 2015, 3007, 3095, 4001, 4014, 4071, 5005, 5033)
# Variants use their own method and rank rows, with the same secondary mechanics.
VARIANTS = {
    2057: (2, 2003), 2058: (2, 2006), 2059: (1, 2015), 2060: (1, 2017),
    3118: (4, 3002), 3119: (4, 3004), 3120: (10, 3095),
    4094: (5, 4014), 4095: (5, 4018), 4098: (9, 4071), 4099: (9, 4072),
    5074: (7, 5033), 5075: (7, 5032), 5076: (8, 5005),
}
RESOURCE_ERRORS = {8: 0x8F, 9: 0x91, 10: 0x90, 25: 0x470A}
QUEST_BOX = 3
STEP_SECONDS = LOGIC_STEP_MS / 1000


@dataclass(frozen=True)
class DamageState:
    group: int
    duration: int
    interval: int
    base: int
    source: int
    scaling: int
    slow: int


@dataclass(frozen=True)
class DamageCycle:
    state: DamageState
    serial: int
    until: float
    amount: int


@dataclass
class RecoveryPulse:
    state: SelfState
    entry: tuple[int, float]
    started: float | None
    paid: int = 0


@dataclass
class NpcShield:
    spec: TimedShield
    group: int
    entry: tuple
    remaining: int
    started: float


@dataclass(frozen=True, slots=True)
class SummonLink:
    master: int
    generation: int
    category: int
    expires: float
    death_counter: StateCounter | None = None
    max_distance: float = 0
    retire_on_end: bool = False
    follow_distance: float = 0

    def active(self, targets, now, child):
        owner = targets.get(self.master)
        return (now < self.expires and owner is not None and owner.health > 0
                and owner.generation == self.generation
                and (not self.max_distance or math.dist(owner.position[::2], child.position[::2])
                     <= self.max_distance + owner.size + child.size))


@dataclass
class Crystal:
    position: tuple[float, float, float]
    navigation: int
    health: int
    owner: int | None = None
    looted: bool = False
    respawn_seconds: int = 0
    remove_at: float | None = None
    empty_seconds: float = 5
    loot_seconds: float = 600
    size: float = 0.0
    physical_defense: int = 0
    resistance: int = 0
    critical_resist: int = 0
    sentry: Sentry | None = None
    training_dummy: bool = False
    station_home: tuple[tuple[float, float, float], int] | None = None
    return_after: float = 0
    airborne_until: float = 0
    launch_height: int = 0
    down_until: float = 0
    standing_until: float = 0
    push_posture: HitPosture | None = None
    push_motion: GroundMotion | None = None
    push_navigation: int = 0
    recover_at: float | None = None
    rolled_drops: tuple[tuple[int, int], ...] | None = field(init=False, default=None)
    generation: int = field(init=False, default=0)
    action_seed: int = field(init=False, default=0)
    attack_area: tuple[float, float, int] = field(init=False, default=(0, 0, 0))
    fight_experience: int = field(init=False, default=0)
    base_max_health: int = field(init=False)
    health_rates: dict[int, int] = field(init=False, default_factory=dict)
    effects: dict[int, tuple[int, float]] = field(init=False, default_factory=dict)
    effect_serial: int = field(init=False, default=0)
    recoveries: dict[int, RecoveryPulse] = field(init=False, default_factory=dict)
    shield: NpcShield | None = field(init=False, default=None)
    summon: SummonLink | None = field(init=False, default=None)
    follow_motion: GroundMotion | None = field(init=False, default=None)
    skill_cooldowns: dict[int, float] = field(init=False, default_factory=dict)
    cycles: dict[tuple[int, int], DamageCycle] = field(init=False, default_factory=dict)
    practice_recasts: dict[int, float | None] = field(init=False, default_factory=dict)
    level: int = 0
    state_resistances: tuple[int, ...] = ()
    object_id: int = 0
    initial_states: tuple[SelfState, ...] = ()
    max_stamina: int = 0
    ai_group: int = 0
    death_action: FightTransition | None = None
    death_reason: int = field(init=False, default=1)
    death_due: float | None = field(init=False, default=None)
    birth_action: FightTransition | None = None
    birth_until: float | None = field(init=False, default=None)
    max_mana: int = 0
    mana: int = field(init=False, default=0)
    stamina: int = field(init=False, default=0)
    exhaustion: tuple[int, tuple[int, float]] | None = field(init=False, default=None)

    def effect_duration(self, combat, group, now, seconds):
        return state_duration(combat, group, seconds, self.effects, now,
                              level=self.level, base=self.state_resistances)

    def refresh_practice_buffs(self, states, now):
        for group, deadline in self.practice_recasts.items():
            if group in self.effects:
                continue
            if deadline is None:
                self.practice_recasts[group] = now + 10
            elif now >= deadline:
                self.apply_effect(group, now + states[group].duration)
                if group in self.effects:
                    self.practice_recasts[group] = None


    def __post_init__(self):
        self.max_health = self.health
        self.stamina = self.max_stamina
        self.mana = self.max_mana
        # Respawn uses dataclasses.replace. Never inherit a dead instance's
        # serials, HP effects or tick deadlines.
        for state in self.initial_states:
            self.apply_effect(state.group, math.inf)
            if state.interval:
                self.recoveries[state.group] = RecoveryPulse(state, self.effects[state.group], None)

    @property
    def max_health(self):
        # GetCalData(12) reads the current rate each time. Removing a
        # permanent effect (including death) must also drop its multiplier.
        base = self.base_max_health
        if not self.health_rates:
            return base
        rate = sum(rate for key, rate in self.health_rates.items() if key in self.effects)
        return int(as_f32(as_f32(base) * as_f32(1 + rate / 10000))) if rate else base

    @max_health.setter
    def max_health(self, value):
        self.base_max_health = value

    def start_state_clock(self, at):
        # Boss rounds can be constructed long before they enter the scene.
        for pulse in self.recoveries.values():
            if pulse.started is None:
                pulse.started = at

    def mana_ratio(self):
        return self.mana * 100 // self.max_mana if self.max_mana else 0

    def health_ratio(self, health):
        # ChgHP divides by the truncated one-percent unit for large health bars.
        ratio = health // (self.max_health // 100) if self.max_health > 1000000 else health * 100 // self.max_health
        return max(int(self.training_dummy and health > 0), ratio)

    def next_serial(self):
        used = {serial for serial, _ in self.effects.values()} | {c.serial for c in self.cycles.values()}
        self.effect_serial, chosen = rules.next_serial(self.effect_serial, used)
        return chosen

    def apply_effect(self, group, until):
        serial = self.next_serial()
        if serial is not None:
            self.effects[group] = serial, until

    def add_self_state(self, combat, state, at):
        existing = self.effects.get(state.group)
        if existing and existing[1] == math.inf:
            return
        if state.attribute_child and state.group not in combat.effects_by_group:
            child = combat.manager.table(204).row(state.attribute_child).cells
            register_effect(combat, state.group, child, state.seconds if child[2] in ("", "0") else None)
        # Reapplying a higher tier replaces its lower tiers outright.
        # Do not run their deletion callbacks over the new state.
        lower = state.on_delete
        while lower:
            self.effects.pop(lower.group, None)
            self.recoveries.pop(lower.group, None)
            lower = lower.on_delete
        self.apply_effect(state.group, at + state.seconds)
        entry = self.effects.get(state.group)
        if entry is not existing and state.shield:
            if self.shield and self.shield.group != state.group and self.effects.get(self.shield.group) is self.shield.entry:
                del self.effects[self.shield.group]
            self.shield = NpcShield(state.shield, state.group, entry, state.shield.capacity, at)
        if entry is not existing and state.interval:
            self.recoveries[state.group] = RecoveryPulse(state, entry, at)

    def release_exhaustion(self, at):
        if self.exhaustion:
            group, entry = self.exhaustion
            if self.effects.get(group) is not entry or at >= entry[1]:
                # PZRestoreST grants NPCs a full bar when the trait is removed.
                self.exhaustion = None
                if self.health:
                    self.stamina = self.max_stamina

    def change_stamina(self, combat, amount, at):
        """ChgST reports underflow. Only damage requests an exhaustion state."""
        if amount < 0 and (self.airborne_until <= at < self.down_until
                           or any(trait_values(combat, self.effects, at, 18))):
            return False
        remaining = self.stamina + amount
        self.stamina = max(0, min(remaining, self.max_stamina))
        return remaining < 0

    def spend_hit_stamina(self, combat, damage, at):
        """Commit one DealDamage charge before applying this hit's new posture."""
        if damage is None or not self.health or not self.max_stamina:
            return False
        self.release_exhaustion(at)
        level = combat.levels.get(self.level)
        if level is None:
            return False
        cost = level.impact_cost(damage, self.max_health, self.max_stamina)
        if not self.change_stamina(combat, -cost, at):
            return False
        group, seconds = (parse_int(combat.manager.table(23).row(i).cells[1]) for i in (43, 44))
        if resists_effect(combat, self.effects, group, at):
            return False
        previous = self.effects.get(group)
        self.apply_effect(group, at + seconds)
        if self.effects.get(group) is previous:
            return False
        self.exhaustion = group, self.effects[group]
        return True

    def shield_balance(self, at):
        shield = self.shield
        if (shield and shield.remaining and self.effects.get(shield.group) is shield.entry
                and shield.started <= at < shield.entry[1]):
            return ShieldBalance(shield.remaining)
        return None

    def commit_shield(self, balance):
        shield = self.shield
        if shield and self.effects.get(shield.group) is shield.entry:
            shield.remaining = balance.remaining
            if balance.broken:
                del self.effects[shield.group]
                self.shield = None

    def restore_state_hp(self, combat, at, amount, percent, *, ticks=1, interval=0):
        # TriggerCycle applies trait 38 to the raw positive value, before
        # converting percentages. A blocked tick is spent, never banked.
        if not self.health or not amount:
            return
        while ticks > 0 and self.health < self.max_health:
            delta = next(trait_values(combat, self.effects, at, 40), 0) if combat is not None else 0
            # If no modifier remains, all outstanding ticks have equal value.
            if not delta:
                gain = state_recovery(self.max_health, amount, percent)
                self.health = min(self.max_health, self.health + ticks * gain)
                break
            gain = state_recovery(self.max_health, max(0, amount + delta), percent)
            self.health = min(self.max_health, self.health + gain)
            ticks -= 1
            at += interval

    def _poll_shield(self, now, combat):
        shield = self.shield
        if not self.health or self.effects.get(shield.group) is not shield.entry:
            self.shield = None
            return
        spec = shield.spec
        if now < shield.entry[1]:
            return
        del self.effects[shield.group]
        self.shield = None
        due = shield.entry[1]
        if shield.group != spec.marker:
            due += spec.delay
            if now < due:
                self.apply_effect(spec.marker, due)
                self.shield = NpcShield(spec, spec.marker, self.effects[spec.marker], 0, shield.entry[1])
                return
        self.restore_state_hp(combat, due, spec.heal_percent, True)

    def poll_recovery(self, now, *, defer_shield=False, combat=None):
        self.start_state_clock(now)
        before = self.health
        if self.shield and not defer_shield:
            self._poll_shield(now, combat)
        for pulse in tuple(self.recoveries.values()):
            # A late poll can span several entire tiers. Use the expiry time,
            # not the poll time, to start a natural successor.
            while self.recoveries.get(pulse.state.group) is pulse:
                state = pulse.state
                entry = self.effects.get(state.group)
                if not self.health or entry is not pulse.entry:
                    del self.recoveries[state.group]
                    if self.health and entry is None and state.on_delete:
                        self.add_self_state(None, state.on_delete, now)
                    break
                end = pulse.entry[1]
                # Count from the original deadline to avoid dropping the final tick.
                elapsed = state.seconds if now >= end else max(0, now - pulse.started)
                count = int(elapsed / state.interval)
                if now < end and now >= pulse.started + (count + 1) * state.interval:
                    count += 1
                if count > pulse.paid:
                    ticks = count - pulse.paid
                    if state.stamina_percent:
                        gain = int(as_f32(self.max_stamina * state.stamina_percent / 100))
                        self.stamina = min(self.max_stamina, self.stamina + ticks * gain)
                    if state.on_tick:
                        generated = state.on_tick
                        for tick in range(pulse.paid + 1, count + 1):
                            at = pulse.started + tick * state.interval
                            if resists_effect(combat, self.effects, generated.group, at):
                                continue
                            previous = self.effects.get(generated.group)
                            self.add_self_state(combat, generated, at)
                            if self.effects.get(generated.group) is not previous:
                                self.restore_state_hp(combat, at, generated.amount, generated.percent)
                    if state.amount:
                        first = pulse.started + (pulse.paid + 1) * state.interval
                        self.restore_state_hp(combat, first, state.amount, state.percent,
                                              ticks=ticks, interval=state.interval)
                    pulse.paid = count
                if now < end:
                    break
                del self.recoveries[state.group]
                if not state.on_delete:
                    break
                del self.effects[state.group]
                self.add_self_state(None, state.on_delete, end)
                pulse = self.recoveries.get(state.on_delete.group)
                if not pulse:
                    break
        return self.health != before

    def knock_down(self, now, duration, height, flight):
        if height:
            if now < self.airborne_until:
                return False
            self.airborne_until = now + flight
            self.launch_height = height
            self.down_until = self.airborne_until + duration
        else:
            if not self.airborne_until and self.down_until > now + duration:
                return False
            self.airborne_until = 0
            self.launch_height = 0
            self.down_until = now + duration
        self.standing_until = 0
        self.stop_push()
        return True

    def stop_push(self):
        self.push_posture = self.push_motion = None
        self.push_navigation = 0

    def die(self, now, owner, *, targets=None, reason=1):
        # Health is already zero on a lethal impact. remove_at marks a
        # completed death even when several impacts arrive in one frame.
        if self.remove_at is not None:
            return
        link = self.summon
        if (reason == 1 and link and link.death_counter and targets is not None
                and link.active(targets, now, self)):
            link.death_counter.apply(targets[link.master])
        self.health = 0
        self.follow_motion = None
        self.stop_push()
        self.station_home = self.recover_at = None
        self.effects.clear()
        self.health_rates.clear()
        self.recoveries.clear()
        self.exhaustion = None
        self.shield = None
        self.skill_cooldowns.clear()
        self.cycles.clear()
        self.airborne_until = 0
        self.launch_height = 0
        self.down_until = 0
        self.standing_until = 0
        self.death_reason = reason
        if reason in (0, 2, 6):
            self.owner = None
            self.rolled_drops = ()
            self.remove_at = now
            return
        self.owner = owner
        if reason == 1 and self.death_action and self.death_action.friendly_hit:
            self.death_due = now + self.death_action.friendly_hit.frame * STEP_SECONDS
        self.remove_at = now + (self.loot_seconds if owner is not None else self.empty_seconds)

    def clear_drop(self, now, *, collected):
        self.owner = None
        self.rolled_drops = ()
        self.looted = collected
        self.remove_at = now + self.empty_seconds

    @staticmethod
    def death_packets(target, reason=1):
        return [struct.pack("<BBHBHHHII", 0x71, 0x85, target, 1, 0, 0, 0, 0, 0),
                struct.pack("<BBHH", 0x71, 0x86, target, 0),
                struct.pack("<BBHB", 0x71, 0x80, target, reason)]


@dataclass(frozen=True)
class MeleeStage:
    method: int
    duration: float
    hit_delay: float
    power_percent: int
    reach: float
    max_angle: int
    area_hit: bool = False
    extra_hits: tuple[float, ...] = ()
    target_limit: int = 1
    knockdown: float = 0
    launch_height: int = 0


@dataclass(frozen=True)
class MeleeCombo:
    stages: tuple[MeleeStage, ...]
    lucky: MeleeStage
    entry_delay: float
    decision_delay: float
    lucky_chance: int


@dataclass(frozen=True)
class SealChain:
    groups: tuple[int, ...]
    durations: tuple[int, ...]
    luck_bonus: tuple[int, ...]
    gain_steps: tuple[int, int]
    consume_step: int
    empowered_percent: int = 0
    empowered_methods: tuple[int, ...] = ()
    skipped_steps: int = 0
    lucky_percent: int = 0
    lucky_trigger: int | None = None

    def stacks(self, group):
        return self.groups.index(group) + 1 if group in self.groups else 0

    def jump_chance(self, chance, stacks):
        return chance * (10000 + (self.luck_bonus[stacks - 1] if stacks else 0)) // 10000


@dataclass(frozen=True)
class Fury:
    group: int
    immediate: int
    interval: int
    gain: int
    duration: int
    animation: float


@dataclass(frozen=True)
class Soldier:
    template: int
    name: str
    level: int
    duration: int
    size: float
    run_speed: float
    recall_distance: float
    attack: int
    spell: int
    skill: int
    reach: float
    duration_steps: int
    release: float
    speed: float
    percentages: tuple[tuple[int, int], ...]
    mark: int
    mark_seconds: int
    break_state: int
    break_seconds: int
    defense_change: int
    weight: int = 100
    contact: tuple = ()
    follow_steps: int = 0
    critical_chances: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class CombatLevel:
    stamina_weight: int
    damage_weight: int
    rage_divisor: int
    physical_factor: int
    spell_factor: int

    @classmethod
    def read(cls, cells):
        stamina, damage, rage, physical, spell = (parse_int(cells[i] or "0") for i in (1, 2, 7, 8, 9))
        return cls(stamina, damage, max(1, rage), physical if physical > 0 else 11, spell if spell > 0 else 3)

    def impact_cost(self, damage, max_hp, max_stamina):
        # DealDamage uses a signed 32-bit imul and idiv, without the guard
        # multiplier. The numerator can overflow on a large boss hit.
        numerator = (max_stamina * damage + 0x80000000) % 0x100000000 - 0x80000000
        denominator = max_hp + self.stamina_weight * max_stamina // 100
        quotient = abs(numerator) // denominator
        return 1 + (-quotient if numerator < 0 else quotient)

    def guard_cost(self, damage, max_hp, max_stamina):
        denominator = max_hp + self.stamina_weight * max_stamina // 100
        return self.damage_weight * max_stamina * damage // denominator + 1


@dataclass(frozen=True)
class Slow:
    group: int
    seconds: int
    modifier: int


@dataclass(frozen=True)
class Regeneration:
    group: int
    family: int
    priority: int
    duration: int
    interval: int
    base: int
    scaling: int


@dataclass(frozen=True)
class TrialSkill:
    reach: float
    cooldown_group: int
    cooldown: int
    damage: int
    cost: int
    mode: int
    cost_delay: float
    release_delay: float
    travel_per_step: float
    repeat_delay: float = 0
    alternate_release_delay: float | None = None
    melee: MeleeCombo | None = None
    auto_approach: bool = False
    resource: int = 8
    physical_percent: int = 0
    spell_percent: int = 0
    spell_scaling: int = 0
    jump_chance: int = 0
    jump_method: int = 0
    jump_delay: float = 0
    contact_reach: float | None = None
    seals: SealChain | None = None
    fury: Fury | None = None
    heal_stamina: int = 0
    guard_free_state: int | None = None
    mana_percent: int = 0
    slow: Slow | None = None
    higher_ranks: tuple[tuple[int, int], ...] = ()
    sword_gain: int = 0
    gain_delay: float = 0
    launch_height: int = 0
    lucky_down: float = 0
    lucky_reach: float | None = None
    contact_arc: int = 180
    lucky_arc: int = 180
    knockdown: float = 0
    target_limit: int = 1
    alternate_recovery: float | None = None
    target_shift: TargetShift | None = None
    spell_base: int = 0
    threat: int = 0

    def recovery_delay(self, lucky):
        if lucky and self.alternate_recovery is not None:
            return self.alternate_recovery
        return self.repeat_delay

    def at_rank(self, rank):
        if rank == 1:
            return self
        if not 2 <= rank <= len(self.higher_ranks) + 1:
            return None
        damage, cost = self.higher_ranks[rank - 2]
        return replace(self, damage=damage, cost=cost)

    def travel_delay(self, distance):
        return travel_delay(distance, self.travel_per_step)


class TrialCombat:
    ground_cast = None
    @staticmethod
    def physical_noncritical(power, luck, base, percent, defense, level, factor):
        attack = base + power * luck * percent // 10000
        reduction = min(10000, defense * 11000 // (defense + level * factor + 100))
        return attack * (10000 - reduction) // 10000

    @staticmethod
    def spell_noncritical(effect, scaling, base, luck, percent, resistance, level, factor):
        attack = (effect * scaling // 100 + base * luck // 100) * percent // 100
        reduction = resistance * 10000 // (resistance + level * factor + 20)
        return attack * (10000 - reduction) // 10000

    @staticmethod
    def cast_method_jump(seed, chance):
        return method_random(seed) % 10000 < chance * 100

    def __init__(self, manager, objects):
        self.manager = manager
        self.definitions = SkillCatalog(manager)
        self.npc_cast_states = {}
        self.resistance_draw = secrets.SystemRandom().randrange
        self.hit_state_draw = secrets.SystemRandom().randrange
        quest = manager.table(102).row(TRIAL_QUEST).cells
        if quest[39:45:3] != ("2", "3") or quest[41:45:3] != ("1", "1"):
            raise ValueError("unsupported novice combat requirements")
        self.item = parse_int(quest[40])
        self.target_key = parse_int(quest[43])
        target_row = manager.table(104).row(self.target_key).cells
        if parse_int(target_row[17]) != self.item or parse_int(target_row[18]) != 1:
            raise ValueError("novice combat target has a different reward")

        factors = manager.table(33)
        self.levels = {key: CombatLevel.read(factors.row(key).cells) for key in factors.by_key if key > 0}
        self.metres_per_yard = parse_float(manager.table(23).row(3).cells[1])
        self.speed_floor = parse_int(manager.table(30).row(28).cells[5])
        if not -10000 < self.speed_floor <= 0:
            raise ValueError("invalid movement speed floor")
        self.push_speed = as_f32(parse_float(manager.table(23).row(66).cells[1]))
        if self.push_speed <= 0:
            raise ValueError("invalid knockback speed")
        self.gravity = as_f32(parse_float(manager.table(23).row(176).cells[1]))
        self.reward_distance = parse_int(manager.table(23).row(57).cells[1])
        self.loot_reach = parse_float(manager.table(23).row(123).cells[1])
        self.loot_task_reach = parse_int(manager.table(23).row(124).cells[1])
        self.skills = {key: self._strike(key) for key in (*RANGED_BASICS, *STRIKES, HEAL_SKILL)}
        self.skills[FURY_SKILL] = self._fury()
        self.skills[GUARD_SKILL] = self._guard()
        self.summon_profiles = {}
        self.soldiers = {}
        self._qimen()
        self.soldier = self.soldiers[SUMMON_SKILL][0]
        for key in MELEE_BASICS:
            self._configure_melee(key)
        self.requirements = self._starter_requirements()
        for key in (*SUMMON_SKILLS[1:], DISMISS_SKILL):
            self.requirements[4, key] = self.requirements[4, SUMMON_SKILL]
        self.hit_dispels = {}
        self.player_areas = {}
        self._advanced_skills()
        self._healing_skills()
        self._offensive_skills()
        compile_units(self)
        self.effects_by_group = {}
        compile_warriors(self)
        compile_qimen(self)
        compile_ranged(self)
        compile_series(self)
        compile_revival(self)
        compile_rings(self)
        compile_buffs(self)
        compile_trajectories(self)
        compile_fire(self)
        compile_scroll(self)
        compile_wind(self)
        compile_mirror(self)
        compile_charms(self)
        compile_banners(self)
        compile_soul(self)
        for group in (18168, 3165):
            child = parse_int(manager.table(205).row(group).cells[3])
            register_effect(self, group, manager.table(204).row(child).cells)
        for key, (career, base) in VARIANTS.items():
            skill = self._strike(key, ranks=1)
            if skill.cooldown_group != self.skills[base].cooldown_group:
                raise ValueError(f"inconsistent variant cooldown {key}")
            self.skills[key] = skill
            self.requirements[career, key] = self.requirements[career, base]
            if base in self.stuns:
                self.stuns[key] = self.stuns[base]
        # Starter variants can reuse a slow already registered by an advanced skill.
        for skill in self.skills.values():
            if skill.slow and skill.slow.group not in self.effects_by_group:
                group = skill.slow.group
                child = parse_int(manager.table(205).row(group).cells[3])
                register_effect(self, group, manager.table(204).row(child).cells)
        self.skill_tables = {}
        self.skill_traits = {}
        for table in GROUP_TABLES:
            for row in manager.table(table).records:
                if row.cells[1].isdigit():
                    key = int(row.cells[1])
                    self.skill_tables[key] = table
                    if row.cells[10] not in ("", "0"):
                        self.skill_traits[key] = parse_int(row.cells[10])
        self.cast_exceptions = {}
        self.cast_forbidden = {}
        self.mobile_skills = set()
        self.motion_methods = {}
        self.method_states = {}
        self.caster_dispels = {}
        self.entry_jumps = {}
        for key in self.skills:
            table = GROUP_TABLE[key // 1000]
            definition = self.definitions[table, key]
            self.cast_exceptions[key] = cast_state_groups(manager, definition.group[7])
            self.cast_forbidden[key] = cast_state_groups(manager, definition.group[13])
            if definition.group[25] == "1":
                self.mobile_skills.add(key)
            methods = definition.methods
            self.motion_methods[key] = tuple((m.frames, parse_int(m.row[8] or "0")) for m in methods)
            if any(m.triggers(20006) for m in methods):
                dispels = MethodDispels.compile(self, definition)
                if dispels:
                    self.caster_dispels[key] = dispels
            for slot, method in enumerate(methods):
                states = tuple(MethodState.hidden(self, method, STEP_SECONDS))
                if states:
                    self.method_states.setdefault(key, {})[slot] = states
            if key in (5007, 5009, 5016, 5036, 5042, GUIDE, SOLDIER_HEAL, *SOLDIER_BUFFS, *SUMMON_SKILLS):
                # A jump still occupies the source method, including its channel.
                (source, destination), = [
                    (i, definition.slot(parse_int(e[7]))) for i, method in enumerate(methods)
                    for e in method.triggers(10006) if e[4] in ("1", "2", "9")]
                frames = sum(m.frames for m in methods[:source + 1])
                self.entry_jumps[key] = frames * STEP_SECONDS, destination
        compile_critical(self)
        compile_ride_skills(self)
        self.crystals = {}
        self.sentry_fights = {}
        self.released_units = {}
        self.drop_tables = None
        for object_id, obj in objects.items():
            if obj["kind"] != "npc":
                continue
            field_enemy = obj["template_id"] in FOX_SENTRY_TEMPLATES and (
                obj.get("area_id") == 3 or obj.get("practice_sentry", False))
            dummy = obj.get("training_dummy", False)
            if obj["template_id"] != 24972 and not field_enemy and not dummy:
                continue
            self.crystals[object_id] = self.create_target(object_id, obj, field_enemy=field_enemy)

    def create_target(self, object_id, obj, *, field_enemy=False):
        manager = self.manager
        definitions, fight = manager.table(82), manager.table(88)
        dummy = obj.get("training_dummy", False)
        boss = bool(obj.get("practice_boss"))
        npc = definitions.row(obj["template_id"]).cells
        template = fight.row(parse_int(npc[4])).cells
        if (field_enemy or boss) and self.drop_tables is None:
            self.drop_tables = DropTables(manager)
        sentry = (Sentry.read(self.definitions, npc, template, self.metres_per_yard, boss=boss)
                  if field_enemy or boss else None)
        if dummy and obj.get("practice_counter"):
            # The same attack methods as the hostile appearance on the wire.
            # Test-only attack power lets a level 100 role survive repeated blocks.
            source = definitions.row(obj.get("practice_template", 25124)).cells
            base = Sentry.read(self.definitions, source, fight.row(parse_int(source[4])).cells,
                               self.metres_per_yard, practice=True)
            level = parse_int(template[1])
            sentry = replace(base, level=level, attack=120, factor=self.levels[level].physical_factor)
        health = 10000 if dummy else parse_int(template[24])
        x, z = obj["position_xz"]
        initial = []
        active = {}
        if not dummy and npc[13]:
            for group in typed_value(npc[13], 4):
                if group <= 0 or resists_effect(self, active, group, 0):
                    continue
                state = SelfState.initial(manager, group)
                if state.attribute_child and group not in self.effects_by_group:
                    register_effect(self, group, manager.table(204).row(state.attribute_child).cells)
                initial.append(state)
                active[group] = len(initial), math.inf
        birth, death = (None, None) if dummy else FightTransition.direct_actions(
            self.definitions, npc, self.metres_per_yard)
        target = Crystal(
            (x, obj["ground_height"], z), int(obj["navigation_id"], 16), health,
            respawn_seconds=obj["refresh"].get("fixed_respawn_seconds", 0),
            empty_seconds=parse_float(manager.table(23).row(74).cells[1]),
            loot_seconds=parse_float(manager.table(23).row(73).cells[1]),
            size=self.character_size(obj["template_id"]),
            training_dummy=dummy,
            physical_defense=2 * parse_int(template[7]) + parse_int(template[14]),
            resistance=parse_int(template[15]),
            critical_resist=npc_critical_resist(template),
            object_id=object_id, level=parse_int(template[1]), state_resistances=npc_resistances(template),
            sentry=sentry, initial_states=tuple(initial),
            max_mana=parse_int(template[25] or "0"), max_stamina=parse_int(template[26] or "0"),
            ai_group=parse_int(npc[8] or "0"), birth_action=birth, death_action=death,
        )
        if dummy and obj.get("practice_dispel"):
            target.practice_recasts = {18168: 0, 3165: 0}
        return target

    def _npc_group(self, actor):
        link = actor.summon
        if link:
            master = self.crystals.get(link.master)
            if master and master.generation == link.generation:
                return master.ai_group
        return actor.ai_group

    def _npc_enemies(self, group):
        try:
            row = self.manager.table(92).row(group).cells
        except LookupError:
            return ()
        return typed_value(row[2], 4) if row[2] else ()

    def resolve_death_hit(self, source, now):
        if source.death_due is None or now < source.death_due:
            return ()
        hit = source.death_action.friendly_hit
        at, source.death_due = source.death_due, None
        group = self._npc_group(source)
        enemies = self._npc_enemies(group)

        def eligible(npc, radius):
            if npc.training_dummy or (npc.summon and not npc.summon.active(self.crystals, at, npc)):
                return False
            other = self._npc_group(npc)
            # GetMayHit mask 4 checks the source's enemy list. For a
            # beneficial method BeHit also checks the reverse direction.
            if other != group and (other in enemies or (hit.beneficial and group in self._npc_enemies(other))):
                return False
            if method_jump_distance(source.position, npc.position, source.size, npc.size) > radius:
                return False
            # BeHit rejects trait 4 before the hit counter advances. A
            # resisted state after an accepted contact still consumes a slot.
            return hit.beneficial or damage_channels(self, npc.effects, at) is not None

        changed = []
        for target, _ in select_targets(self.crystals.items(), source.position, radius=hit.radius,
                                        limit=hit.limit, allow_overlap=True, by_id=True, in_range=eligible):
            npc = self.crystals[target]
            before = npc.health_ratio(npc.health)
            self._apply_friendly_hit(npc, hit, at)
            if npc.health_ratio(npc.health) != before:
                changed.append(target)
        return changed

    def _apply_friendly_hit(self, npc, hit, at):
        self.apply_ranked_state(npc, hit.state, at, hit.family, hit.priority)

    def apply_ranked_state(self, npc, state, at, family_id, priority):
        if resists_effect(self, npc.effects, state.group, at):
            return
        replaced = []
        if family_id:
            for key, (_, until) in npc.effects.items():
                if until <= at:
                    continue
                family = self.manager.table(205).row(key).cells
                if parse_int(family[6] or "0") == family_id:
                    if parse_int(family[7] or "0") > priority:
                        return
                    replaced.append(key)
        # Allocate before dropping the lower tier. A full serial window
        # must not clear an existing state on a rejected contact.
        serial = npc.next_serial()
        if serial is None:
            return
        for key in replaced:
            del npc.effects[key]
            npc.recoveries.pop(key, None)
        entry = npc.effects[state.group] = serial, at + state.seconds
        if state.attribute_child:
            # DirectAddStateGroup walks child IDs in order. TriggerOnce
            # changes the maximum before TriggerCycle reads attribute 12.
            effect = self.effects_by_group.get(state.group)
            if effect is None:
                child = self.manager.table(204).row(state.attribute_child).cells
                effect = register_effect(self, state.group, child)
            rate = effect.modifiers.get((1, 4))
            if rate:
                npc.health_rates[state.group] = rate
        if state.interval:
            npc.recoveries[state.group] = RecoveryPulse(state, entry, at)
        elif state.amount:
            npc.restore_state_hp(self, at, state.amount, state.percent)

    def _advanced_skills(self):
        def row(table, key):
            return self.manager.table(table).row(key).cells

        group = row(181, DODGE_SKILL)
        entry, normal, free = [row(182, key) for key in typed_value(group[2], 4)]
        event, = [e for k in typed_value(normal[2], 4) if (e := row(183, k))[2] == "10007"]
        if normal[19] != "94" or normal[37] != "-20" or normal[6] != free[6] or event[4] != "8":
            raise ValueError("unexpected dodge methods")
        delay = parse_int(entry[6]) * STEP_SECONDS
        self.dodge_speed = parse_int(event[6]) / 1000
        redirect, = [e for k in typed_value(normal[2], 4) if (e := row(183, k))[2] == "10010"]
        self.dodge_angle = parse_int(redirect[5])
        self.dodge_distance = parse_int(redirect[7]) * self.metres_per_yard
        self.dodge_duration = parse_int(normal[6]) * STEP_SECONDS
        self.dodge_immunity = parse_int(row(204, typed_value(row(205, 94)[3], 4)[-1])[2])
        self.root_duration = parse_int(row(204, parse_int(row(205, 12003)[3]))[2])
        self.skills[DODGE_SKILL] = TrialSkill(0, 0, 0, 0, 0, 0, delay, delay, 0, resource=10)
        for career in range(1, 11):
            self.requirements[career, DODGE_SKILL] = self.requirements[career, GUARD_SKILL]

        for key in (CHARGE_SKILL, RESONANCE_SKILL, ROOT_SKILL):
            group = row(193, key)
            methods = [row(194, i) for i in typed_value(group[2], 4)]
            paying, = [m for m in methods if m[39] == "-20001"]
            cost_at = sum(parse_int(m[6]) for m in methods[:methods.index(paying)])
            events = [row(195, i) for i in typed_value(paying[2], 4)]
            gain, = [e for e in events if e[2] == "20011" and e[4] == "4"]
            hit, = [e for e in events if e[2] == "10001"]
            ranks = row(209, key)
            is_root = key == ROOT_SKILL
            amounts = [(parse_int(ranks[7 + i] or "0"), parse_int(ranks[11 + i])) for i in
                       range(0, 130 if is_root else 13, 13)]
            self.skills[key] = TrialSkill(
                parse_int(methods[0][10] or "0") * self.metres_per_yard, parse_int(group[20]),
                self._value(group[21], 13), *amounts[0], 0, cost_at * STEP_SECONDS,
                (cost_at + parse_int(hit[3])) * STEP_SECONDS, 0,
                repeat_delay=sum(parse_int(m[6]) for m in methods) * STEP_SECONDS,
                auto_approach=bool(parse_int(group[5]) & 2), physical_percent=parse_int(paying[32] or "0"),
                contact_reach=parse_int(hit[5]) * self.metres_per_yard if is_root else None,
                sword_gain=parse_int(gain[5]), gain_delay=(cost_at + parse_int(gain[3])) * STEP_SECONDS,
                higher_ranks=tuple(amounts[1:]))
        resonance = row(204, parse_int(row(205, 75)[3]))
        self.resonance = parse_int(resonance[2]), parse_int(resonance[10])
        if min(self.resonance) <= 0:
            raise ValueError("invalid resonance timing")
        self.skills[FROST_SKILL] = self._strike(FROST_SKILL)
        self._sword_spenders(row)
        self._sword_methods(row)
        for key in (CHARGE_SKILL, RESONANCE_SKILL, FROST_SKILL, ROOT_SKILL, *SWORD_SPENDERS):
            self.requirements[3, key] = self.requirements[3, SWORD_SKILL]
        group = row(193, VIGOUR_SKILL)
        entry, normal, _, finish = [row(194, k) for k in typed_value(group[2], 4)]
        instant, pulse = [row(204, parse_int(row(205, parse_int(normal[col]))[3])) for col in (19, 22)]
        self.vigour = (parse_int(instant[17]), parse_int(normal[22]), parse_int(pulse[2]),
                       parse_int(pulse[10]), parse_int(pulse[17]))
        if instant[2] != "-2" or min(self.vigour) <= 0:
            raise ValueError("invalid vigour state")
        self.skills[VIGOUR_SKILL] = TrialSkill(
            0, parse_int(group[20]), parse_int(group[21]), 0, 0, 0, 0, parse_int(entry[6]) * STEP_SECONDS, 0,
            repeat_delay=sum(parse_int(m[6]) for m in (entry, normal, finish)) * STEP_SECONDS)
        self.requirements[10, VIGOUR_SKILL] = self.requirements[10, 3095]

    def _sword_methods(self, row):
        # Ordinary path for the isolated profile (no talent points). Indices
        # into 193 identify the selected branch, not independent skills.
        def events(m, kind):
            return [e for i in typed_value(m[2], 4) if (e := row(195, i))[2] == kind]

        self.sword_methods = {}
        for key, paths, ranks in (
                (3049, (0, 2, 3), 10), (3117, (0, 2, 3), 1), (3020, (0, 2, 3), 4),
                (3010, (0, 1), 10), (3011, (0, 1), 5), (3012, (0, 1), 1), (3050, (0,), 8),
                (3014, (0, 1, 2), 1), (3017, (0, 1), 1), (3019, (0, 1, 2, 3, 6), 8),
                (3048, (0, 1, 2, 4), 10), (3068, (0, 1, 2, 3), 3), (3089, (0, 1, 4), 3),
                (3122, (0, 1, 3), 1)):
            group, values = row(193, key), row(209, key)
            methods = [row(194, i) for i in typed_value(group[2], 4)]
            route = [methods[i] for i in paths]
            self.sword_methods[key] = methods
            paying, = [m for m in route if m[39] == "-20001"]
            elapsed = 0
            for m in route:
                if m == paying:
                    cost_at = elapsed
                for e in events(m, "20011") if m[2] else ():
                    if e[4] == "4":
                        change_at = elapsed + parse_int(m[6] if e[1] == "4" else e[3])
                        change = parse_int(e[5])
                elapsed += parse_int(m[6] or "0")
            contact_reach = None
            if key == 3017:
                hit, = events(paying, "10001")
                dispel, = events(paying, "20006")
                if (hit[4] != "2" or cost_at + parse_int(hit[3]) != change_at
                        or dispel[1] != "2" or tuple(dispel[4:8]) != ("2", "2", "1", "0")):
                    raise ValueError("unexpected friendly sword cleanse")
                self.hit_dispels[key] = StateDispel.on_hit(self, dispel)
                contact_reach = parse_int(hit[5]) * self.metres_per_yard
            limits = [(parse_int(values[i + 7] or "0"), parse_int(values[i + 11])) for i in range(0, ranks * 13, 13)]
            self.skills[key] = TrialSkill(
                self._value(route[0][10], 9) * self.metres_per_yard, parse_int(group[20]),
                300 if group[21] == "-100300" else self._value(group[21], 13), *limits[0], 0,
                cost_at * STEP_SECONDS, change_at * STEP_SECONDS, 0,
                repeat_delay=elapsed * STEP_SECONDS, auto_approach=bool(parse_int(group[5] or "0") & 2),
                physical_percent=100 if limits[0][0] else 0, sword_gain=change,
                gain_delay=change_at * STEP_SECONDS, higher_ranks=tuple(limits[1:]), contact_reach=contact_reach)
            self.requirements[3, key] = self.requirements[3, SWORD_SKILL]
        for key, count in ((3116, 1), (3070, 3)):
            self.skills[key] = replace(self._strike(key, ranks=count), sword_gain=1,
                                       gain_delay=(28 if key == 3116 else 10) * STEP_SECONDS)
            self.requirements[3, key] = self.requirements[3, SWORD_SKILL]
        unit = row(199, 1813)
        event = row(200, parse_int(unit[2]))
        self.array = (parse_int(unit[4]), parse_int(event[3]), parse_int(event[5]) * self.metres_per_yard,
                      parse_int(self.sword_methods[3020][2][11]))
        if self.array[:2] != (250, 25) or event[2] != "10001":
            raise ValueError("unexpected sword array pulse")
        probe, many, single, finish = self.sword_methods[DASH_SKILL]
        protect, = events(probe, "20024")
        move, = events(probe, "10007")
        sample, = events(probe, "10002")
        probe_hit = row(200, parse_int(row(199, parse_int(sample[4]))[2]))
        self.dash_group = parse_int(protect[5])
        self.dash_move = parse_int(move[3]), parse_int(move[6]) / 1000
        self.dash_probe = parse_int(sample[3]), parse_int(probe_hit[5]) * self.metres_per_yard
        self.dash_branches = {}
        for index, method in enumerate((many, single), 1):
            strikes = events(method, "10001")
            steps = tuple(parse_int(probe[6]) + parse_int(e[3] or "0") for e in strikes)
            if any(e[5] != probe_hit[5] for e in strikes) or events(method, "20006")[-1][6] != protect[5]:
                raise ValueError("unexpected dash strike or protection end")
            self.dash_branches[index] = steps, parse_int(method[11]), parse_int(method[32])
        self.dash_mitigation, = (parse_int(e[8].split("*")[2])
                                 for i in typed_value(row(205, self.dash_group)[3], 4)
                                 if (e := row(204, i))[8].startswith("1*70*"))
        self.sword_states = {}
        for group in (73, 12145, self.dash_group, 2141, *range(12101, 12106), *range(2111, 2121), *range(12121, 12129),
                      *range(2146, 2161), *range(12137, 12140), *range(12142, 12145), *range(12147, 12150)):
            effects = [row(204, i) for i in typed_value(row(205, group)[3], 4) if i > 0]
            duration = max(parse_int(e[2] or "0") for e in effects)
            self.sword_states[group] = duration, effects[0]

    def _sword_spenders(self, row):
        def events(m, kind):
            return [ev for i in typed_value(m[2], 4) if (ev := row(195, i))[2] == kind]

        group, ranks = row(193, SHADOW_SKILL), row(209, SHADOW_SKILL)
        method = row(194, parse_int(group[2]))
        spend, = events(method, "20011")
        if spend[4:6] != ("4", "-1") or method[19] != "-20001":
            raise ValueError("unexpected shadow step method")
        self.shadow_states = {}
        for rank, offset in enumerate((0, 13), 1):
            state = parse_int(ranks[15 + offset])
            effect = row(204, typed_value(row(205, state)[3], 4)[0])
            if effect[3] != "53":
                raise ValueError("unexpected shadow immunity")
            self.shadow_states[rank] = state, parse_int(effect[2])
        self.skills[SHADOW_SKILL] = TrialSkill(
            0, parse_int(group[20]), self._value(group[21], 13), 0, parse_int(ranks[11]), 0, 0,
            parse_int(spend[3]) * STEP_SECONDS, 0, repeat_delay=parse_int(method[6]) * STEP_SECONDS,
            higher_ranks=((0, parse_int(ranks[24])),))

        group, ranks = row(193, BURST_SKILL), row(209, BURST_SKILL)
        keys = typed_value(group[2], 4)
        methods = [row(194, i) for i in keys]
        jump, = events(methods[1], "10006")
        decision = sum(parse_int(m[6]) for m in methods[:2]) * STEP_SECONDS
        if jump[4] != "8" or methods[1][39] != "-20001":
            raise ValueError("unexpected burst decision")
        alternate = keys.index(parse_int(jump[7]))
        self.burst_branches = {}
        for lucky, selector in enumerate((2, alternate)):
            for branch in events(methods[selector], "10006"):
                count = parse_int(branch[5]) - 63
                index = keys.index(parse_int(branch[7]))
                method = methods[index]
                spend, = events(method, "20011")
                shot, = events(method, "20018")
                if (branch[4] != "1" or spend[4] != "4" or parse_int(spend[5]) != -count
                        or spend[3] != shot[3] or method[31] != "-20001"):
                    raise ValueError("unexpected burst sword count")
                delay, speed = self.projectile(method, event_table=195)
                self.burst_branches[lucky, count] = (0x80 | index, self._value(method[32], 15), delay, speed)
        first, other = (self.burst_branches[i, 1] for i in (0, 1))
        for lucky, reference in enumerate((first, other)):
            if any(self.burst_branches[lucky, i][2:] != reference[2:] for i in range(1, 4)):
                raise ValueError("inconsistent burst flight")
        amounts = [(parse_int(ranks[7 + i]), parse_int(ranks[11 + i])) for i in range(0, 130, 13)]
        self.skills[BURST_SKILL] = TrialSkill(
            parse_int(methods[0][10]) * self.metres_per_yard, parse_int(group[20]), parse_int(group[21]),
            *amounts[0], 0, decision, decision + first[2], first[3],
            repeat_delay=decision + parse_int(methods[3][6]) * STEP_SECONDS,
            alternate_release_delay=decision + other[2], auto_approach=bool(parse_int(group[5]) & 2),
            physical_percent=first[1], jump_chance=parse_int(jump[5]), jump_method=0x80 | alternate,
            jump_delay=decision, higher_ranks=tuple(amounts[1:]))

    def flight_duration(self, height):
        # CServerCha::SetStatus(5) stores the initial vertical speed as float,
        # then truncates the round trip to whole logic frames.
        speed = as_f32(math.sqrt(2 * height * as_f32(self.metres_per_yard) * self.gravity))
        return int(2 * speed / self.gravity) * STEP_SECONDS

    def _offensive_skills(self):
        def row(t, k):
            return self.manager.table(t).row(k).cells

        self.stuns = {}
        for career, key, starter in ((1, 2017, 2015), (1, 2037, 2015), (2, 2006, 2003),
                                     (4, 3002, 3005), (4, 3004, 3005), (5, 4018, 4014),
                                     (9, 4072, 4071), (2, 2033, 2003), (2, 2034, 2003), (5, 4033, 4014),
                                     (6, 4009, 4001), (7, 5032, 5033), (8, 5008, 5005)):
            table = GROUP_TABLE[key // 1000]
            group = row(table, key)
            methods = [row(table + 1, k) for k in typed_value(group[2], 4)]
            if group[10] != "2048" or group[6] not in ("72", "88"):
                raise ValueError(f"unexpected equipment or targeting {key}")
            self.requirements[career, key] = self.requirements[career, starter]
            if key not in (4009, 4033, 5008):
                self.skills[key] = self._strike(key)
                if key in (4018, 4072):
                    triggers = {m[19:21] for m in methods if m[16] == "1"}
                    (stun, chance), = triggers
                    data = row(204, parse_int(row(205, parse_int(stun))[3]))
                    if chance != "100" or data[3] != "1401":
                        raise ValueError(f"unexpected stun {key}")
                    self.stuns[key] = parse_int(stun), parse_int(data[2])
                continue
            ranks = row(209, key)
            method, = [m for m in methods if m[39] == "-20001"]
            if method[19:21] != ("-20001", "100"):
                raise ValueError(f"unexpected periodic trigger {key}")
            cost_at = sum(parse_int(m[6]) for m in methods[:methods.index(method)]) * STEP_SECONDS
            reach = None
            if key == 4033:
                hit, = [e for i in typed_value(method[2], 4) if (e := row(table + 2, i))[2] == "10001"]
                delay, speed = parse_int(hit[3]) * STEP_SECONDS, 0
                reach = parse_int(hit[5]) * self.metres_per_yard
            else:
                delay, speed = self.projectile(method, event_table=table + 2)
            amounts = [(parse_int(ranks[8 + i] or "0"), parse_int(ranks[11 + i])) for i in range(0, 130, 13)]
            self.skills[key] = TrialSkill(
                self._value(methods[0][10], 9) * self.metres_per_yard, parse_int(group[20]), self._value(group[21], 13),
                *amounts[0], 0, cost_at, cost_at + delay, speed,
                repeat_delay=sum(parse_int(m[6]) for m in methods) * STEP_SECONDS,
                auto_approach=bool(parse_int(group[5]) & 2), contact_reach=reach,
                spell_percent=self._value(method[34], 16), spell_scaling=parse_int(ranks[2] or "100"),
                higher_ranks=tuple(amounts[1:]))

        self.qimen_marks = {}
        marks = row(205, 13141)
        for group, next_group in zip(typed_value(marks[14], 4), typed_value(marks[15], 4), strict=True):
            info = row(205, group)
            effect = row(204, parse_int(info[3]))
            kind, stat, bonus = typed_value(effect[8], 4)
            if (kind, stat) != (1, 38):
                raise ValueError("unexpected qimen output modifier")
            self.qimen_marks[group] = next_group, parse_int(info[16] or "0"), parse_int(effect[2]), bonus
        self.damage_states = {}
        for key, count in ((2033, 10), (3010, 10), (3019, 10), (4009, 10), (4033, 10), (5008, 10), (5009, 10),
                           (2043, 5), (5048, 10), (5067, 3), (3090, 3), (3104, 10), (3106, 10), (4073, 10)):
            ranks = row(209, key)
            for rank in range(1, count + 1):
                first = parse_int(ranks[15 + (rank - 1) * 13])
                info = row(205, first)
                chain = typed_value(info[14], 4) if key in (2033, 2043) else (first,)
                if key in (2033, 2043) and list(typed_value(info[15], 4)) != [chain[1], chain[2], chain[2]]:
                    raise ValueError("unexpected bleed progression")
                states = []
                for group in chain:
                    state = row(205, group)
                    effects = [row(204, k) for k in typed_value(state[3], 4) if k > 0]
                    loss, = [e for e in effects if parse_int(e[13] or "0") < 0]
                    kind, scale = typed_value(loss[19], 4) if loss[19] not in ("", "0") else (0, 0)
                    slow = 0
                    if key == 4009:
                        modifier, = [typed_value(e[8], 4) for e in effects if e[3] == "10"]
                        if tuple(modifier[:2]) != (1, 28):
                            raise ValueError("unexpected arc slow")
                        slow = modifier[2]
                    duration, interval = parse_int(loss[2]), parse_int(loss[10])
                    if ((state[5] == "1") != (key not in (2043, 5067, 3090, 3104))
                            or interval <= 0 or duration < interval
                            or kind not in (0, 1, 2) or parse_int(loss[12] or "0")):
                        raise ValueError(f"unexpected damage state {group}")
                    states.append(DamageState(group, duration, interval, -parse_int(loss[13]), kind, scale, slow))
                self.damage_states[key, rank] = tuple(states)

    def _healing_skills(self):
        self.skills[5002] = self._strike(5002)
        self.requirements[8, 5002] = self.requirements[8, 5005]
        self.regeneration = {}
        for career, key, equipment in ((5, GOURD_HEAL, 4014), (7, 5021, HEAL_SKILL), (8, 5003, 5005)):
            table = GROUP_TABLE[key // 1000]
            group = self.manager.table(table).row(key).cells
            start, method = (self.manager.table(table + 1).row(i).cells for i in typed_value(group[2], 4))
            ranks = self.manager.table(209).row(key).cells
            cost_at = parse_int(start[6]) * STEP_SECONDS
            if method[39] != "-20001" or group[10] != "2048":
                raise ValueError(f"unexpected healing cost or equipment {key}")
            if key == 5003:
                delay, speed = self.projectile(method, event_table=table + 2)
                reach = None
            else:
                hit, = (e for i in typed_value(method[2], 4)
                        if (e := self.manager.table(table + 2).row(i).cells)[2] == "10001")
                delay, speed = parse_int(hit[3]) * STEP_SECONDS, 0
                reach = parse_int(hit[5]) * self.metres_per_yard
            if key in REGEN_SKILLS:
                if method[19:21] != ("-20001", "100"):
                    raise ValueError(f"unexpected regeneration trigger {key}")
                for offset in range(0, 130, 13):
                    state = parse_int(ranks[15 + offset])
                    info = self.manager.table(205).row(state).cells
                    effect = self.manager.table(204).row(typed_value(info[3], 4)[0]).cells
                    kind, scaling = typed_value(effect[19], 4)
                    regen = Regeneration(state, parse_int(info[6]), parse_int(info[7]), parse_int(effect[2]),
                                         parse_int(effect[10]), parse_int(effect[13]), scaling)
                    if (kind != 1 or regen.base <= 0 or regen.interval <= 0 or regen.duration < regen.interval
                            or regen.duration % regen.interval or parse_int(effect[12] or "0")):
                        raise ValueError(f"unsupported periodic heal {state}")
                    self.regeneration[key, offset // 13 + 1] = regen
            elif method[33] != "-20001" or group[6] != "1":
                raise ValueError("unexpected gourd recovery")
            amounts = [(parse_int(ranks[8 + i]) if key == GOURD_HEAL else 0, parse_int(ranks[11 + i]))
                       for i in range(0, 130, 13)]
            self.skills[key] = TrialSkill(
                self._value(start[10], 9) * self.metres_per_yard, parse_int(group[20]), self._value(group[21], 13),
                *amounts[0], 0, cost_at, cost_at + delay, speed,
                repeat_delay=cost_at + parse_int(method[6]) * STEP_SECONDS,
                auto_approach=bool(parse_int(group[5] or "0") & 2), contact_reach=reach,
                spell_percent=self._value(method[34], 16), spell_scaling=parse_int(ranks[2] or "100"),
                higher_ranks=tuple(amounts[1:]))
            self.requirements[career, key] = self.requirements[career, equipment]

    def _qimen(self):
        def row(table, key):
            return self.manager.table(table).row(key).cells

        def trigger(method, kind, table=195):
            event, = [e for k in typed_value(method[2], 4) if (e := row(table, k))[2] == kind]
            return event

        def state(key):
            return row(204, parse_int(row(205, key)[3]))

        for key in (COMMAND_SKILL, *SUMMON_SKILLS):
            group = row(193, key)
            methods = [row(194, k) for k in typed_value(group[2], 4)]
            method = methods[-1]
            prior = sum(parse_int(m[6]) for m in methods[:-1])
            event = trigger(method, "10001")
            mana = parse_int(row(209, key)[11])
            if method[39] != "-20001" or parse_int(group[21]) <= 0:
                raise ValueError("unsupported Qimen consumption")
            self.skills[key] = TrialSkill(
                parse_int(method[10] or "0") * self.metres_per_yard, parse_int(group[20]), parse_int(group[21]),
                0, max(mana, 0), 0, prior * STEP_SECONDS, (prior + parse_int(event[3])) * STEP_SECONDS, 0,
                repeat_delay=(prior + parse_int(method[6])) * STEP_SECONDS, mana_percent=max(-mana, 0),
                auto_approach=bool(parse_int(group[5]) & 2), contact_reach=parse_int(event[5]) * self.metres_per_yard)
            if key == COMMAND_SKILL:
                mark = parse_int(method[19])
            else:
                summon = trigger(method, "20014")
                if summon[3] != event[3] or summon[4] not in ("20", "21", "22") or state(parse_int(summon[7]))[13] != "100":
                    raise ValueError("unsupported soldier creation")
                self.soldiers[key] = self._soldier_choices(summon, mark, row, trigger, state)
        for key in SOLDIER_BUFFS:
            create = row(194, typed_value(row(193, key)[2], 4)[1])
            self.soldiers[key] = self._soldier_choices(trigger(create, "20014"), mark, row, trigger, state)
        self.soldier_health = {key: parse_int(row(88, parse_int(row(82, choices[0].template)[4]))[24])
                               for key, choices in self.soldiers.items()}
        group = row(193, DISMISS_SKILL)
        initial, last = [row(194, k) for k in typed_value(group[2], 4)]
        event = trigger(initial, "10001")
        self.skills[DISMISS_SKILL] = TrialSkill(
            parse_int(event[5]) * self.metres_per_yard, parse_int(group[20]), parse_int(group[21]),
            0, parse_int(row(209, DISMISS_SKILL)[11] or "0"), 0, 0, parse_int(event[3]) * STEP_SECONDS, 0,
            repeat_delay=(parse_int(initial[6]) + parse_int(last[6])) * STEP_SECONDS)

    def _soldier_choices(self, summon, mark, row, trigger, state):
        template = parse_int(summon[5])
        npc = row(82, template)
        fight = row(88, parse_int(npc[4]))
        category = row(306, parse_int(summon[4]))
        self.summon_profiles[template] = (parse_int(summon[4]), parse_int(npc[4]))
        choice = row(500, parse_int(npc[5]))
        actions = typed_value(choice[5], 4)
        if choice[2] != "14" or category[12] != "1" or sum(actions[::2]) != 100:
            raise ValueError("unexpected Qimen summon AI")
        result = []
        for weight, skill in zip(actions[::2], actions[1::2], strict=True):
            check, normal, enhanced = [row(218, k) for k in typed_value(row(217, skill)[2], 4)]
            jump = trigger(check, "10006", 219)
            if (jump[4] != "9" or parse_int(jump[5]) != mark or jump[7] != enhanced[1]
                    or normal[6] != enhanced[6]):
                raise ValueError("unsupported soldier attack selection")
            contact = ()
            if summon[4] == "20":
                release, speed = self.projectile(normal, event_table=219)
                if self.projectile(enhanced, event_table=219) != (release, speed):
                    raise ValueError("unexpected soldier projectile")
            else:
                hits = tuple(trigger(m, "10001", 219) for m in (normal, enhanced))
                if hits[0][3] != hits[1][3]:
                    raise ValueError("inconsistent Qimen melee timing")
                contact = tuple((parse_int(e[5]) * self.metres_per_yard, parse_int(e[7])) for e in hits)
                release, speed = parse_int(hits[0][3]) * STEP_SECONDS, 0
            armor = parse_int(enhanced[19])
            debuff = state(armor)
            kind, stat, cent = typed_value(debuff[8], 4)
            if (kind, stat) != (1, 15):
                raise ValueError("unsupported soldier armor effect")
            result.append(Soldier(
                template, npc[0], parse_int(fight[1]), parse_int(category[7]), self.character_size(template),
                parse_float(self.character_appearance(template)[38]) / 1000, parse_float(category[6]),
                parse_int(fight[27]), npc_spell_power(fight), skill, parse_int(check[10]) * self.metres_per_yard,
                parse_int(check[6]) + parse_int(normal[6]), parse_int(check[6]) * STEP_SECONDS + release,
                speed, tuple((parse_int(m[32] or "0"), parse_int(m[34] or "0")) for m in (normal, enhanced)),
                mark, parse_int(state(mark)[2]), armor, parse_int(debuff[2]), cent, weight, contact,
                parse_int(category[5] or "0"), npc_chances(fight)))
        return tuple(result)

    def _guard(self):
        group = self.manager.table(181).row(GUARD_SKILL).cells
        entry, normal, free = [self.manager.table(182).row(k).cells for k in typed_value(group[2], 4)]
        jump, = [self.manager.table(183).row(k).cells for k in typed_value(entry[2], 4)]
        state = parse_int(self.manager.table(23).row(275).cells[1])
        if (jump[2] != "10006" or parse_int(jump[5]) != state or jump[7] != free[1]
                or normal[16] != "6" or free[16] != "6" or normal[6] != free[6]):
            raise ValueError("unsupported starter guard methods")
        active = parse_int(entry[6]) * STEP_SECONDS
        return TrialSkill(0, 0, 0, 0, 0, 0, active, active + parse_int(normal[6]) * STEP_SECONDS, 0,
                          guard_free_state=state)

    def _fury(self):
        group = self.manager.table(190).row(FURY_SKILL).cells
        methods = [self.manager.table(191).row(k).cells for k in typed_value(group[2], 4)]
        events = [self.manager.table(192).row(k).cells for k in typed_value(methods[0][2], 4)]
        gain, = [e for e in events if e[2] == "20010" and e[4] == e[6] == "1"]
        apply, = [e for e in events if e[2] == "10001" and e[1] == "4" and e[4] == "3"]
        state_id = parse_int(methods[0][19])
        state = self.manager.table(205).row(state_id).cells
        data = self.manager.table(204).row(parse_int(state[3])).cells
        effect = Fury(state_id, parse_int(gain[5]), parse_int(data[10]), parse_int(data[15]), parse_int(data[2]),
                      sum(parse_int(m[6]) for m in methods) * STEP_SECONDS)
        if effect.interval <= 0 or effect.duration <= 0 or parse_int(methods[0][20]) != 100:
            raise ValueError("invalid starter rage state")
        return TrialSkill(0, parse_int(group[20]), parse_int(group[21]), 0, 0, 0, parse_int(gain[3]) * STEP_SECONDS,
                          (parse_int(methods[0][6]) + parse_int(apply[3])) * STEP_SECONDS, 0, fury=effect)

    def _starter_requirements(self):
        requirements = {}
        careers = self.manager.table(CAREER_TABLE)
        items = self.manager.table(ITEM_TABLE)
        for career in range(1, 11):
            row = careers.row(career)
            equipment = {EQUIPMENT_SLOTS.get(parse_int(items.row(key).cells[2])): key
                         for key in configured_item_ids(careers, row, 12)}
            for key in configured_item_ids(careers, row, 13):
                flags = parse_int(self.manager.table(GROUP_TABLE[key // 1000]).row(key).cells[10])
                slots = tuple((slot, equipment[slot]) for slot, mask in ((1810, 1024), (1811, 2048)) if flags & mask)
                requirements[career, key] = slots
        return requirements

    def attack_rejection(self, key, physical, spell, save=None):
        """TestUseSkill checks physical then spell terms for each method in order."""
        table = self.skill_tables.get(key)
        if table is None:
            return 0
        rank = None
        for method in self.definitions[table, key].methods:
            for channel, restricted in enumerate((physical, spell)):
                if not restricted:
                    continue
                column = 31 + 2 * channel
                flat, rate = (parse_int(v or "0") for v in method.row[column:column + 2])
                if not (flat or rate):
                    continue
                if key in self.skills:
                    if flat == -20001:
                        if rank is None:
                            rank = max(1, read_player_skills(save).get(key, 1)) if save else 1
                        levels = self.manager.table(209).row(key).cells
                        flat = parse_int(levels[7 + channel + 13 * (rank - 1)] or "0")
                    if 100000 <= -rate < 110000:
                        rate = -rate - 100000
                    elif rate < 0 and 10000 < -rate % 100000 < 20000:
                        rate = self._value(str(rate), 15 + channel)
                if flat or rate:
                    return 0x52F if channel else 0x52E
        return 0

    def _value(self, raw, talent_column):
        value = parse_int(raw or "0")
        if value >= 0:
            return value
        # Untrained first-login ranks. 2003 references the 200000 bank.
        key = (-value % 100000) - 10000
        if not 0 < key < 10000:
            raise ValueError(f"unsupported starter talent {raw}")
        return typed_value(self.manager.table(206).row(key).cells[talent_column], 4)[0]

    def _strike(self, key, *, ranks=10):
        base = VARIANTS.get(key, (None, key))[1]
        table = GROUP_TABLE[key // 1000]
        group = self.manager.table(table).row(key).cells
        keys = typed_value(group[2], 4)
        methods = [self.manager.table(table + 1).row(k).cells for k in keys]
        events = self.manager.table(table + 2)
        level = self.manager.table(209).row(key).cells

        def find(index, kind):
            return [e for k in typed_value(methods[index][2], 4)
                    if (e := events.row(k).cells)[2] == kind]

        def elapsed(stop):
            return sum(parse_int(m[6]) for m in methods[:stop]) * STEP_SECONDS

        # Follow the ordinary path up to the first attack. An alternate may
        # itself start with a state check (4071) before its projectile.
        def strike(start):
            for i in range(start, len(methods)):
                if find(i, "20018"):
                    release, speed = self.projectile(methods[i], event_table=table + 2)
                    return i, elapsed(i) - elapsed(start) + release, speed, None
                if find(i, "10001"):
                    hit, = find(i, "10001")
                    return (i, elapsed(i) - elapsed(start) + parse_int(hit[3]) * STEP_SECONDS,
                            0, parse_int(hit[5]) * self.metres_per_yard)
            raise ValueError(f"no strike for {key}")

        index, release, speed, contact = strike(0)
        method = methods[index]
        alternate_recovery = None
        cost_delay = jump_chance = jump_method = jump_delay = 0
        cost_field, cost_column = "0", None
        resource = 8
        alternate = None
        basic = key in RANGED_BASICS
        if key == 2037:
            if method[40] != "-20001":
                raise ValueError("unexpected claw cost")
            cost_delay, resource, cost_field, cost_column = elapsed(index), 9, method[40], 12
        elif not basic:
            (cost_index, resource, cost_field, cost_column), = [
                (i, attr, m[field], column)
                for i, m in enumerate(methods[:index])
                for field, column, attr in ((39, 11, 8), (40, 12, 9), (50, None, 25))
                if parse_int(m[field] or "0")]
            cost_delay = elapsed(cost_index + 1)
            (decision, jump), = [(i, e) for i in range(index) for e in find(i, "10006") if e[4] == "8"]
            jump_chance = parse_int(jump[5])
            jump_delay = elapsed(decision + 1)
            branch = keys.index(parse_int(jump[7]))
            jump_method = 0x80 | branch
            alt_index, delay, alt_speed, alt_contact = strike(branch)
            if (methods[alt_index][31:35] != method[31:35] or alt_speed != speed
                    or (alt_contact != contact and base != 2006) or jump_delay < cost_delay):
                raise ValueError(f"unsupported alternate strike for {key}")
            alternate = jump_delay + delay
            alternate_recovery = jump_delay + elapsed(alt_index + 1) - elapsed(branch)

        physical = 100 if key == FROST_SKILL and method[32] == "-100100" else self._value(method[32], 15)
        spell = self._value(method[34], 16)

        def rank_values(offset):
            # CSkillMngBase::GetSkillData only shifts table 209 references.
            # Method constants, talent references and the shared scaling stay fixed.
            flat = [parse_int(level[offset + col] or "0") if method[field] == "-20001"
                    else parse_int(method[field] or "0") for field, col in ((31, 7), (33, 8))]
            cost = (parse_int(level[offset + cost_column] or '0') if cost_field == "-20001"
                    else self._value(cost_field, 33))
            if all(flat) or not (physical or spell) or (not basic and (not any(flat) or (cost <= 0 and key != 2018))):
                raise ValueError(f"unsupported strike values for {key} at offset {offset}")
            return sum(flat), cost

        knockdown, lucky_down, height, limit = 0, 0, 0, 1
        contact_arc = lucky_arc = 180
        if base in (2006, 2017, 2037, 3004, 4018, 4072, 5032):
            other = methods[alt_index] if alternate is not None else method
            if method[16] == "5" and method[16:18] == other[16:18]:
                height = parse_int(method[17])
                knockdown = parse_int(method[18]) * STEP_SECONDS
                lucky_down = parse_int(other[18]) * STEP_SECONDS
            elif method[16] == "1" and method[16:18] == other[16:18]:
                knockdown = parse_int(method[17]) * STEP_SECONDS
            else:
                raise ValueError(f"unexpected posture {key}")
            if contact is not None:
                contact_arc = parse_int(find(index, "10001")[0][7])
                lucky_arc = parse_int(find(alt_index, "10001")[0][7]) if alternate is not None else contact_arc
        if base in (3002, 3004):
            if not any(e[4:6] == ("0", "13141") and e[3] == "0" for e in find(0, "20024")):
                raise ValueError("missing qimen mark")
        if key == 2034:
            for i in (index, alt_index):
                hit, = find(i, "10001")
                if hit[4] != "1" or hit[7] != "180" or methods[i][11] != method[11]:
                    raise ValueError("unexpected sweep arc")
            limit = parse_int(method[11])
        damage, cost = rank_values(0)
        higher_ranks = () if basic else tuple(rank_values(13 * step) for step in range(1, ranks))
        seals = None
        stamina = 0
        slow = None
        if base in (5005, 5033):
            state_id = parse_int(method[19])
            state = self.manager.table(205).row(state_id).cells
            data = self.manager.table(204).row(parse_int(state[3])).cells
            kind, stat, modifier = typed_value(data[8], 4)
            if (method[20] != "100" or methods[alt_index][19:21] != method[19:21]
                    or (kind, stat) != (1, 28) or not -10000 <= modifier < 0):
                raise ValueError("unsupported starter slow")
            slow = Slow(state_id, parse_int(data[2]), modifier)
        if key in (HEAL_SKILL, 5002):
            state = self.manager.table(205).row(parse_int(method[19])).cells
            recovery = self.manager.table(204).row(parse_int(state[3])).cells
            if (method[7] != "1" or method[20] != "100" or recovery[2] != "-2"
                    or methods[alt_index][19:21] != method[19:21]):
                raise ValueError("unsupported starter heal")
            stamina = parse_int(recovery[16])
        if base in (3095, 4071, 4072, 4073, 4075):
            normal, = find(index, "20024")
            lucky, = find(alt_index, "20024")
            first = parse_int(normal[5])
            chain = self.manager.table(205).row(first).cells
            groups = tuple(typed_value(chain[14], 4))
            if groups[0] != first or tuple(typed_value(chain[15], 4)) != groups[1:] + groups[-1:]:
                raise ValueError(f"invalid starter seal chain {first}")
            states = [self.manager.table(204).row(parse_int(self.manager.table(205).row(g).cells[3])).cells
                      for g in groups]
            durations = tuple(parse_int(state[2]) for state in states)
            gains = (parse_int(normal[3]), parse_int(lucky[3]))
            if base == 3095:
                bonuses = [typed_value(s[8], 4) for s in states]
                clear = self.manager.table(205).row(parse_int(lucky[5])).cells
                if any(tuple(b[:2]) != (1, 51) for b in bonuses) or parse_int(clear[6]) != first:
                    raise ValueError("invalid ring seal effect")
                seals = SealChain(groups, durations, tuple(b[2] for b in bonuses), gains, gains[1])
            else:
                def boosted(i):
                    trigger_group = 7506 if key == 4073 and i == alt_index else groups[-1]
                    trigger, = [e for e in find(i - 1, "10006") if e[4] == "1" and parse_int(e[5]) == trigger_group]
                    dest = keys.index(parse_int(trigger[7]))
                    remove, = find(dest, "20006")
                    if (parse_int(remove[6]) != groups[-1] or self.projectile(methods[dest], event_table=table + 2)
                            != self.projectile(methods[i], event_table=table + 2)):
                        raise ValueError("invalid wind seal consumption")
                    return 0x80 | dest, parse_int(remove[3]), self._value(methods[dest][34], 16)

                left, right = boosted(index), boosted(alt_index)
                if left[1] != right[1] or parse_int(lucky[5]) != first:
                    raise ValueError("inconsistent wind seal branches")
                seals = SealChain(groups, durations, (0,) * len(groups), gains, left[1], left[2],
                                  (left[0], right[0]), parse_int(methods[index - 1][6]), right[2],
                                  7506 if key == 4073 else None)
        return TrialSkill(
            self._value(methods[0][10], 9) * self.metres_per_yard, parse_int(group[20]), self._value(group[21], 13),
            damage, cost, 2 if basic else 0, cost_delay, release, speed,
            parse_int(method[6]) * STEP_SECONDS if basic else elapsed(index + 1), alternate,
            alternate_recovery=alternate_recovery,
            auto_approach=bool(parse_int(group[5]) & 2), resource=resource,
            physical_percent=physical, spell_percent=spell, spell_scaling=parse_int(level[2] or "100"),
            jump_chance=jump_chance, jump_method=jump_method, jump_delay=jump_delay, contact_reach=contact,
            seals=seals, heal_stamina=stamina, slow=slow, higher_ranks=higher_ranks,
            knockdown=knockdown, target_limit=limit, launch_height=height, lucky_down=lucky_down,
            lucky_reach=alt_contact if base == 2006 else None, contact_arc=contact_arc, lucky_arc=lucky_arc,
            sword_gain=int(key == FROST_SKILL), gain_delay=release if key == FROST_SKILL else 0,
        )

    def _configure_melee(self, skill_id):
        table = GROUP_TABLE[skill_id // 1000]
        group = self.manager.table(table).row(skill_id).cells
        keys = typed_value(group[2], 4)
        methods = self.manager.table(table + 1)
        events = self.manager.table(table + 2)

        def stage(key):
            method = methods.row(key).cells
            hits = [events.row(event).cells for event in typed_value(method[2], 4)
                    if events.row(event).cells[2] == "10001"]
            hit = hits[0]
            scope = parse_int(hit[4])
            flat = (self.manager.table(209).row(skill_id).cells[7] if method[31] == "-20001" else method[31])
            if (parse_int(flat or "0") or parse_int(hit[6]) or scope not in (0, 1)
                    or len(hits) != parse_int(method[12]) or any(e[4:8] != hit[4:8] for e in hits)):
                raise ValueError("unsupported novice melee attack adjustment")
            return MeleeStage(keys.index(key), parse_int(method[6]) * STEP_SECONDS,
                              parse_int(hit[3]) * STEP_SECONDS, parse_int(method[32]),
                              parse_int(hit[5]) * self.metres_per_yard, parse_int(hit[7]), scope == 1,
                              tuple(parse_int(e[3]) * STEP_SECONDS for e in hits[1:]), parse_int(method[11]),
                              parse_int(method[18] if method[16] == "5" else method[17]) * STEP_SECONDS
                              if method[16] in ("1", "5") else 0,
                              parse_int(method[17]) if method[16] == "5" else 0)

        decision = methods.row(keys[4]).cells
        jump, = [events.row(event).cells for event in typed_value(decision[2], 4)
                 if events.row(event).cells[2] == "10006" and events.row(event).cells[4] == "8"]
        combo = MeleeCombo(
            tuple(stage(keys[i]) for i in (2, 3, 5)), stage(parse_int(jump[7])),
            sum(parse_int(methods.row(key).cells[6]) for key in keys[:2]) * STEP_SECONDS,
            parse_int(decision[6]) * STEP_SECONDS, parse_int(jump[5]),
        )
        reach = parse_int(methods.row(keys[0]).cells[10]) * self.metres_per_yard
        self.skills[skill_id] = TrialSkill(
            reach, parse_int(group[20]), parse_int(group[21]), 0, 0, 0, 0,
            combo.entry_delay + combo.stages[0].hit_delay, 0, melee=combo,
            auto_approach=bool(parse_int(group[5]) & 2),
        )

    def projectile(self, method, *, event_table=186):
        events = self.manager.table(event_table)
        release, = [events.row(key).cells for key in typed_value(method[2], 4)
                    if events.row(key).cells[2] == "20018"]
        delay, speed, _, _ = projectile_trigger(self.manager, release)
        return delay, speed

    def character_size(self, template):
        return parse_float(self.character_appearance(template)[24])

    def character_appearance(self, template):
        appearance = parse_int(self.manager.table(82).row(template).cells[5])
        return self.manager.table(83).row(appearance).cells

    @staticmethod
    def in_range(position, crystal, reach):
        return math.dist((position[0], position[2]), (crystal.position[0], crystal.position[2])) <= reach

    def in_cast_range(self, save, position, crystal, skill):
        return self.in_ground_range(save, position, crystal, skill.reach)

    def in_ground_range(self, save, position, crystal, reach):
        size = self.character_size(read_player_attributes(save)[0])
        if self.ground_cast is not None:
            in_range, _ = self.ground_cast(position, crystal.position, size, crystal.size, reach, 0)
            return in_range
        distance = self.horizontal_distance(position, crystal)
        # The world core stores the distance and both size subtractions as float32.
        effective_distance = as_f32(as_f32(as_f32(distance) - as_f32(size)) - as_f32(crystal.size))
        return effective_distance <= reach

    def travel_delay(self, position, crystal, skill):
        if self.ground_cast is not None:
            _, steps = self.ground_cast(position, crystal.position, 0, 0, 0, skill.travel_per_step)
            return steps * STEP_SECONDS
        return skill.travel_delay(self.horizontal_distance(position, crystal))

    @staticmethod
    def horizontal_distance(position, crystal):
        return math.hypot(position[0] - crystal.position[0], position[2] - crystal.position[2])

    def action_packets(self, position, actor, target, skill_id, mode):
        crystal = self.crystals[target]
        return self.target_packets(position, actor, target, skill_id, mode, crystal)

    def target_packets(self, position, actor, target, skill_id, mode, recipient, *, current_yaw=None):
        x, _, z = recipient.position
        if current_yaw is not None and (target == actor or (position[0], position[2]) == (x, z)):
            yaw, facing = current_yaw, None
        else:
            yaw = world_heading(position, recipient.position)
            facing = struct.pack("<BBHH", 0x71, 0x83, actor, 0x8000 | yaw)
        # CServerCha::UseSkill seeds every cast from RandF (nonnegative i32).
        # Alternate branches can be table-driven even when skill.jump_chance is zero.
        seed = secrets.randbits(31)
        cast = encode_skill_start(actor, skill_id, target if skill_id != LOOT_SKILL else 0, mode, seed,
                                  yaw, x, z, recipient.navigation)
        return facing, cast

    def begin(self, save, position, task, visible, actor, states=(), *, ride=None):
        target = task["target_id"]
        skill_id = task["skill_id"]
        skill = self.skills.get(skill_id)
        crystal = self.crystals.get(target)
        if (skill is None or skill_id in HEAL_SKILLS or skill_id in SELF_SKILLS or crystal is None
                or ((crystal.health <= 0) != (skill_id == 5006))
                or visible.get(target) != "npc" or not self.can_cast(save, skill_id, states, ride=ride)
                or not self.in_cast_range(save, position, crystal, skill)):
            return None
        return self.action_packets(position, actor, target, skill_id, skill.mode)

    def resource_cost(self, save, skill, states=()):
        if skill.resource == 10:
            if self.skills[GUARD_SKILL].guard_free_state in states:
                return 0
            return self._vital_limits(save, read_player_attributes(save), states)[1] * 20 // 100
        cost = skill.cost
        if skill.mana_percent:
            atbs = read_player_attributes(save)
            spirit = primary_stat(self, states, 2, atbs[5] + flat_equipment_attributes(self, save)[2])
            cost = (10 * spirit + atbs.get(13, 0)) * skill.mana_percent // 100
        return adjusted_mana_cost(self, states, cost) if skill.resource == 8 else cost

    def learned_skill(self, save, skill_id):
        skill = self.skills.get(skill_id)
        return skill.at_rank(read_player_skills(save).get(skill_id, 0)) if skill else None

    def can_cast(self, save, skill_id, states=(), *, ride=None):
        if ride_rejection(self, ride, skill_id):
            return False
        if skill_id in getattr(self, "ride_contacts", {}):
            atbs = read_player_attributes(save)
            return atbs.get(1) in self.levels and atbs.get(7, 0) > 0
        skill = self.learned_skill(save, skill_id)
        atbs = read_player_attributes(save)
        required = self.requirements.get((atbs.get(42), skill_id))
        if skill_id in SOUL_REQUIRED and not self.soul_stances.intersection(states):
            return False
        if (skill is None or required is None or atbs.get(1) not in self.levels or atbs.get(7, 0) <= 0
                or atbs.get(skill.resource, 0) < self.resource_cost(save, skill, states)):
            return False
        equipped = {item["position_code"]: item for item in read_player_items(save).values()}
        for slot, key in required:
            item = equipped.get(slot)
            if not item or (slot == 1810 and item["wear"] <= 0):
                return False
            if item["template_id"] != key:
                if slot != 1810:
                    return False
                cells = self.manager.table(ITEM_TABLE).row(item["template_id"]).cells
                if cells[2] != "100" or not _eligible(cells, atbs):
                    return False
        return True

    def pay_cost(self, save, skill_id, states=(), *, ride=None):
        if not self.can_cast(save, skill_id, states, ride=ride):
            return None
        skill = self.skills[skill_id]
        if skill.higher_ranks:
            skill = self.learned_skill(save, skill_id)
            if skill is None:
                return None
        cost = self.resource_cost(save, skill, states)
        if not cost:
            return save, None
        remaining = read_player_attributes(save)[skill.resource] - cost
        return (update_player_attribute(save, skill.resource, remaining),
                encode_player_attribute(skill.resource, remaining))

    def _vital_limits(self, save, attrs, states=()):
        gear = flat_equipment_attributes(self, save)
        body = attrs[4] + gear[1]
        hp = 10 * body + attrs.get(12, 0)
        toughness = attrs[6] + gear[3]
        if states:
            hp = maximum_health(self, hp, states, body=body)
            toughness = primary_stat(self, states, 3, toughness)
        return hp, toughness // 2 + attrs.get(15, 0)

    def recover(self, save, actor, previous, second, *, fighting, guarding, idle, hp_bonus=0, mana_bonus=0, states=()):
        """CServerChaPlayer::Logic pulses for ordinary fight attributes with state bonuses."""
        attrs = read_player_attributes(save)
        if attrs.get(7, 0) <= 0 or attrs.get(1) not in self.levels:
            return save, ()
        changes = {}
        packets = []

        def restore(index, cap, amount, flag=None):
            current = attrs.get(index, 0)
            if amount <= 0 or current >= cap:
                return
            value = min(cap, current + amount)
            changes[index] = value
            packets.append(encode_player_attribute(index, value))
            if flag is not None:
                packets.append(struct.pack("<BBHBHHHII", 0x71, 0x85, actor, flag, value * 100 // cap, 0, 0, 0, 0))

        periods = second // 3 - previous // 3
        stamina_ticks = second // 5 - previous // 5
        if (periods and not fighting) or stamina_ticks:
            gear = flat_equipment_attributes(self, save)
            if periods and not fighting:
                body = primary_stat(self, states, 1, attrs[4] + gear[1])
                spirit = primary_stat(self, states, 2, attrs[5] + gear[2])
                restore(7, 10 * (attrs[4] + gear[1]) + attrs.get(12, 0) + hp_bonus, (12 + body // 12) * periods, 8)
                if attrs.get(33) != 2 and attrs[42] != 10:
                    restore(8, 10 * spirit + attrs.get(13, 0), (10 + spirit // 5 + mana_bonus) * periods, 9)
        if attrs.get(26, 0):
            restore(25, attrs[26], 10 * (second - previous), 0x2A)
        if stamina_ticks:
            column = 3 if guarding else 4 if not fighting else 6 if idle else 5
            divisor = parse_int(self.manager.table(33).row(attrs[1]).cells[column])
            if divisor > 0:
                cap = primary_stat(self, states, 3, attrs[6] + gear[3]) // 2 + attrs.get(15, 0)
                restore(10, cap, (cap // divisor) * stamina_ticks)
        return (update_player_attributes(save, changes), packets) if changes else (save, ())

    def block_hit(self, save, pending, now, damage, method_flags, states=(), *, guarding=None):
        """Return the stamina update for a guarded hit, or None if damage passes through."""
        if guarding is None:
            guarding = bool(pending and pending.skill_id == GUARD_SKILL and pending.started
                            and pending.cost_at <= now < pending.release_at)
        if not guarding or damage < 0 or method_flags & (1 << 12):
            return None
        attrs = read_player_attributes(save)
        level = self.levels.get(attrs.get(1))
        if attrs.get(7, 0) <= 0 or level is None:
            return None
        if self.skills[GUARD_SKILL].guard_free_state in states:
            return save, None
        cost = level.guard_cost(damage, *self._vital_limits(save, attrs, states))
        stamina = max(0, attrs.get(10, 0) - cost)
        return update_player_attribute(save, 10, stamina), encode_player_attribute(10, stamina)

    def regeneration_effect(self, caster, key, states=()):
        regen = self.regeneration[key, read_player_skills(caster)[key]]
        if key == 2024:
            return regen, self._vital_limits(caster, read_player_attributes(caster), states)[0] * regen.base // 100
        effect = primary_stat(self, states, 2, read_player_attributes(caster)[5] + flat_equipment_attributes(self, caster)[2]) // 10
        return regen, regen.base + effect * regen.scaling // 10000

    def heal(self, caster, recipient, luck, key=HEAL_SKILL, *, hp_bonus=0, percent=None, bonus=0, restore_stamina=True,
             states=(), critical=None, recipient_states=()):
        skill = self.learned_skill(caster, key)
        if skill is None or key not in (5043, 5044, *DIRECT_HEALS, *RING_HEALS, HEAL_SKILL, 5002, GOURD_HEAL, GUIDE, SOLDIER_HEAL):
            raise ValueError("invalid healing rank")
        source = read_player_attributes(caster)
        gear = flat_equipment_attributes(self, caster)
        effect = primary_stat(self, states, 2, source[5] + gear[2]) // 10 + modifier(self, states, 0, 22)
        amount = self.spell_noncritical(effect, skill.spell_scaling, skill.damage, luck,
                                        percent or skill.spell_percent, 0, source[1], self.levels[source[1]].spell_factor)
        if critical is not None:
            method = self.critical_methods.get((key, 0), (0, 0, 0))
            amount = critical.player(self, amount, 18, source, gear, states, method)
        stamina = skill.heal_stamina if restore_stamina else 0
        if stamina < 0:
            stamina = self._vital_limits(recipient, read_player_attributes(recipient), recipient_states)[1] * (-stamina) // 100
        return self.restore_health(recipient, amount + bonus, stamina, hp_bonus=hp_bonus, recipient_states=recipient_states)

    def restore_health(self, recipient, amount, stamina=0, *, hp_bonus=0, recipient_states=()):
        attrs = read_player_attributes(recipient)
        if attrs.get(7, 0) <= 0 or attrs.get(1) not in self.levels:
            raise ValueError("invalid healing recipient")
        max_hp, max_stamina = self._vital_limits(recipient, attrs, recipient_states)
        max_hp += hp_bonus
        updated = recipient
        private = []
        for attr, value, limit in ((7, amount, max_hp), (10, stamina, max_stamina)):
            current = attrs.get(attr, 0)
            if current < limit and value > 0:
                new = min(limit, current + value)
                updated = update_player_attribute(updated, attr, new)
                private.append(encode_player_attribute(attr, new))
        restored = max(0, min(amount, max_hp - attrs[7]))
        ratio = (attrs[7] + restored) * 100 // max(1, max_hp)
        return updated, private, restored, ratio

    def hit(self, save, target, skill_id, *, luck=None, melee_percent=None, spell_percent=None, penetration=0,
            output_bonus=0, stage=None, spell_penetration=0, states=(), critical=None, branch=0, lucky=False, at=0, shield=None):
        crystal = self.crystals[target]
        skill = self.skills[skill_id]
        if (crystal.health <= 0 or skill_id in HEAL_SKILLS or skill_id == COMMAND_SKILL
                or (skill_id in SELF_SKILLS and skill_id not in (RING_AREA, ARRAY_SKILL, *FIRE_AREA, 2027, *WIND_SELF, *MIRROR_AREA))):
            return None
        if skill.higher_ranks:
            skill = self.learned_skill(save, skill_id)
            if skill is None:
                return None
        critical = critical or CriticalRoll()
        method = getattr(self, "critical_methods", {}).get((skill_id, branch), (0, 0, 0))
        percent = skill.physical_percent if melee_percent is None else melee_percent
        spell = skill.spell_percent if spell_percent is None else spell_percent
        if stage:
            percent, spell = stage.physical, stage.spell
        # TrialSkill.damage stores the primary base. A coefficient override
        # changes its multiplier, never which channel owns that base. Series
        # stages select their own channels independently of the aggregate.
        if skill_id in getattr(self, "ride_contacts", {}):
            # Mount methods carry both flat terms even with a zero physical
            # multiplier. Never reassign the physical base to the spell.
            physical_base, spell_base = skill.damage, skill.spell_base
        elif percent or (stage is None and skill.physical_percent):
            physical_base = skill.damage
            spell_base = stage.spell_base if stage else skill.spell_base
        else:
            physical_base = 0
            spell_base = skill.damage if spell or (stage is None and skill.spell_percent) else 0
        defending = live_effects(crystal.effects, at)
        physical_part = spell_part = None
        flat = skill.damage if stage is None else 0
        level = 0
        if percent or physical_base or spell or spell_base:
            atbs = read_player_attributes(save)
            equipment = flat_equipment_attributes(self, save)
            level = atbs[1]
            factors = self.levels.get(level)
            if factors is None:
                return None
            flat = 0
            if percent or physical_base:
                if skill_id == 2061:
                    # Method column 59 selects physical defense as the power for this hit only.
                    attack = 2 * primary_stat(self, states, 3, atbs[6] + equipment[3]) + equipment[15]
                else:
                    attack = player_physical_power(self, atbs, equipment, states)
                physical_part = DamagePart(attack, physical_base, percent,
                                           max(0, self._defense(crystal, defending) - penetration),
                                           factors.physical_factor, 5 * (atbs.get(3, 0) + equipment[0]))
            if spell or spell_base:
                effect = primary_stat(self, states, 2, atbs.get(5, 0) + equipment[2]) // 10 + modifier(self, states, 0, 22)
                spell_part = DamagePart(effect, spell_base, spell, max(0, self._resistance(crystal, defending) - spell_penetration),
                                        factors.spell_factor, 4 * (atbs.get(5, 0) + equipment[2]), skill.spell_scaling)
        hit = SkillHit(level=level, luck=luck, physical=physical_part, spell=spell_part, flat=flat,
                       attacking=states, defending=defending, critical_resist=crystal.critical_resist,
                       method=method, output_bonus=incoming_bonus(self, defending, states, output_bonus))
        return self._settle_direct(save, target, hit, critical, at, lucky, shield=shield)

    def _settle_direct(self, save, target, hit, critical, at, lucky=False, *, shield=None):
        crystal = self.crystals[target]
        damage = hit.resolve(self, critical, channels=damage_channels(self, crystal.effects, at),
                             reduction_bonus=modifier(self, hit.defending, 1, 39))
        if damage is None:
            return None
        return self._settle_hit(save, target, damage, critical.landed, lucky, at=at, shield=shield)

    def _resistance(self, crystal, effects=None):
        effects = crystal.effects if effects is None else effects
        return spell_resistance(self, effects, crystal.resistance)

    def _defense(self, crystal, effects=None):
        effects = crystal.effects if effects is None else effects
        defense = crystal.physical_defense + modifier(self, effects, 0, 15)
        defense += sum(self.electric_states[g][2] for g in effects if g in self.electric_states)
        for group in effects:
            if 2146 <= group <= 2160:
                defense += 2 * typed_value(self.sword_states[group][1][8], 4)[2]
                break
        if effects and self.soldier.break_state in effects:
            defense = defense * (10000 + self.soldier.defense_change) // 10000
        return max(0, defense * (10000 + modifier(self, effects, 1, 15)) // 10000)

    def soldier_order_hit(self, save, target, key, unit, luck, *, states=(), critical=None, at=0, shield=None):
        spec = self.soldier_orders.get(key) or self.soldier_skills[key]
        return self._unit_hit(save, target, unit, luck, states, critical, spec.physical_percent,
                              spec.spell_percent, spec.physical_base, spec.spell_base, spec.scaling, at=at, shield=shield)

    def soldier_hit(self, save, target, marked, luck, unit=None, *, states=(), critical=None, at=0, shield=None):
        unit = unit or self.soldier
        return self._unit_hit(save, target, unit, luck, states, critical, *unit.percentages[int(marked)], at=at, shield=shield)

    def _unit_hit(self, save, target, unit, luck, states, critical, physical, spell,
                  physical_base=0, spell_base=0, scaling=100, *, at, shield=None):
        crystal = self.crystals[target]
        factors = self.levels[unit.level]
        critical = critical or CriticalRoll()
        defending = live_effects(crystal.effects, at)
        physical_part = spell_part = None
        attack, magic = unit.attack, unit.spell
        physical_chance, spell_chance = unit.critical_chances
        if modifier(self, states, 1, 0) or modifier(self, states, 1, 2):
            _, row = self.summon_profiles[unit.template]
            stats = self.manager.table(88).row(row).cells
            strength, spirit = int(stats[4] or 0), int(stats[6] or 0)
            lost_strength = primary_rate_delta(self, states, 0, strength)
            lost_spirit = primary_rate_delta(self, states, 2, spirit)
            # Preserve the table's precalculated totals. Only add the
            # difference caused by the temporary change to the base stat.
            base = strength + unit.level + int(stats[11] or 0)
            attack += (base + lost_strength) // 5 - base // 5
            magic += (spirit + lost_spirit) // 10 - spirit // 10
            physical_chance += 5 * lost_strength
            spell_chance += 4 * lost_spirit
        if physical or physical_base:
            power = attack + modifier(self, states, 0, 14) + modifier(self, states, 0, 16)
            defense = max(0, self._defense(crystal, defending) - modifier(self, states, 0, 45))
            physical_part = DamagePart(max(0, power), physical_base, physical, defense,
                                       factors.physical_factor, physical_chance)
        if spell or spell_base:
            power = magic + modifier(self, states, 0, 22)
            resistance = max(0, self._resistance(crystal, defending) - modifier(self, states, 0, 46))
            spell_part = DamagePart(max(0, power), spell_base, spell, resistance,
                                    factors.spell_factor, spell_chance, scaling)
        hit = SkillHit(level=unit.level, luck=luck, physical=physical_part, spell=spell_part,
                       attacking=states, defending=defending, critical_resist=crystal.critical_resist,
                       output_bonus=incoming_bonus(self, defending, states))
        return self._settle_direct(save, target, hit, critical, at, shield=shield)

    def _settle_hit(self, save, target, damage, critical=False, lucky=False, *, at=0, shield=None):
        crystal = self.crystals[target]
        if not damage:
            return save, crystal.health, [], [], False
        incoming = damage
        if shield:
            damage = shield.absorb_primary(damage)
        extras = extra_hits(self, crystal.effects, at, incoming, shield)
        if not damage and not extras:
            return save, crystal.health, [], [], False
        health = max(1 if crystal.training_dummy else 0, crystal.health - damage - sum(extras))
        updated, own = save, []
        quest = (read_player_quest_units(save).get(TRIAL_QUEST)
                 if not health and crystal.sentry is None and read_player_quest_status(save, TRIAL_QUEST) == 2 else None)
        public = [struct.pack("<BBHBHHHII", 0x71, 0x85, target, 8, crystal.health_ratio(health), 0, 0, 0, 0),
                  *(struct.pack("<BBHIB", 0x71, 0x91, target, value, 5) for value in extras)]
        if damage:
            public.append(struct.pack("<BBHIB", 0x71, 0x91, target, damage, 19 if lucky else 6 if critical else 5))
        if not health:
            public.extend(crystal.death_packets(target))
            if crystal.sentry is not None:
                own.extend(self.sentry_drop_packets(target))
        if quest is not None and any(item["template_id"] == self.item and item["box"] == QUEST_BOX
                                     for item in read_player_items(save).values()):
            quest = None
        if quest is not None:
            own.append(self.drop_packet(target))
            if quest[5] < 1:
                updated = update_quest_progress(updated, TRIAL_QUEST, 1, 1)
                own.append(struct.pack("<BBBHB B", 0x71, 0xB7, 0x0C, TRIAL_QUEST, 1, 0))
        # BeHit uses the rolled damage for a warrior attacker. The x2 path
        # belongs to the recipient. No coefficient modifiers at first login.
        atbs = read_player_attributes(save)
        if atbs.get(33) == 2:
            current = atbs.get(9, 0)
            rage = min(atbs[14], current + damage // self.levels[atbs[1]].rage_divisor)
            if rage != current:
                updated = update_player_attribute(updated, 9, rage)
                own.append(encode_player_attribute(9, rage))
        return updated, health, public, own, quest is not None or (not health and bool(crystal.rolled_drops))

    def sentry_drop_packets(self, target):
        # A fatal contact may be retried before its packets are committed.
        npc = self.crystals[target]
        if npc.rolled_drops is None:
            npc.rolled_drops = () if npc.summon else self.drop_tables.roll(npc.sentry)
        return self.drop_packets(target)

    def drop_packet(self, target):
        return struct.pack("<BBHB3sH", 0x71, 0x8D, target, 0, b"\x01\x00\x00", self.item)

    def drop_packets(self, target):
        npc = self.crystals[target]
        if npc.sentry is None:
            return [self.drop_packet(target)]
        return [struct.pack("<BBHB3sH", 0x71, 0x8D, target, index, quantity.to_bytes(3, "little"), template)
                for index, (template, quantity) in enumerate(npc.rolled_drops or ())]

    def owns_drop(self, actor, target, *, save, now):
        crystal = self.crystals.get(target)
        if (crystal is None or crystal.health or crystal.owner != actor or crystal.looted
                or crystal.remove_at is None or now >= crystal.remove_at or read_player_attributes(save).get(7, 0) <= 0):
            return False
        if crystal.sentry is not None:
            return bool(crystal.rolled_drops)
        return (read_player_quest_status(save, TRIAL_QUEST) == 2
                and not any(item["template_id"] == self.item and item["box"] == QUEST_BOX
                            for item in read_player_items(save).values()))

    def open_loot(self, actor, position, target, *, save, now):
        return (self.owns_drop(actor, target, save=save, now=now)
                and self.in_ground_range(save, position, self.crystals[target], self.loot_reach))

    def release_uncollected_loot(self, actor, now):
        for crystal in self.crystals.values():
            if crystal.owner != actor or crystal.looted:
                continue
            crystal.clear_drop(now, collected=False)

    def collect(self, save, actor, position, target, now, *, monotonic):
        if not self.open_loot(actor, position, target, save=save, now=monotonic):
            return None
        units, capacities = read_player_inventory(save)
        inventory = GiftInventory(self.manager, units, capacities, now)
        crystal = self.crystals[target]
        box = MAIN_BAG if crystal.sentry else QUEST_BOX
        drops = crystal.rolled_drops if crystal.sentry else ((self.item, 1),)
        for index, (template, count) in enumerate(drops):
            if template == MONEY:
                balance = read_player_attributes(save).get(35, 0) + count
                if balance >= 2 ** 31:
                    return None
                save = update_player_attribute(save, 35, balance)
                inventory.packets.append(encode_player_attribute(35, balance))
            else:
                if not inventory.add([template, count], box, notice=3):
                    return None
                recipient = "您".encode("gbk")
                inventory.packets.append(struct.pack("<BBBBBiBB", 0x71, 0xFF, 6, 4, 1, 1013, 3, len(recipient))
                                         + recipient + struct.pack("<BiBi", 1, template, 1, count))
            inventory.packets.append(struct.pack("<BBHB3sH", 0x71, 0x8D, target, index, bytes(3), 0))
        return inventory.save(save), inventory.packets
