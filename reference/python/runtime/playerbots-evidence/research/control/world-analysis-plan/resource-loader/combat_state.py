"""Combat timing, summons and sentry state, independent of the gateway."""

from collections import deque
from dataclasses import dataclass, field, replace
import math
import rust_combat_state as rules
from typing import Any
from ride_skills import RideSeat
from skill_runtime import GroundMotion, NpcGroundMotion, SkillFlight, SkillPursuit
from field_combat import AttackAction, ThreatSearch
from skill_catalog import AreaCast, BranchCast, ProjectileAction, SequenceCast
from combat_units import GroundAim
from combat_effects import DispelCursor, FearWalk, StateDispel, maximum_health, modifier, npc_resistances, resists_effect, state_duration
from combat_critical import CriticalRoll, HealingRoll
from trial_combat import Regeneration, SUMMON_SKILL, DamageCycle


@dataclass(frozen=True)
class HealingTarget:
    peer: "GatewayPeerSession"
    generation: int
    health: int
    position: tuple[float, float, float]
    size: float
    navigation: int


@dataclass
class HealingCycle:
    state: Regeneration
    caster_id: int
    amount: int
    next_tick: float
    remaining: int


@dataclass(frozen=True)
class BufferedSkill:
    body: bytes
    target: int
    generation: int | None
    soldier_actor: int | None
    at: float | None
    ride: RideSeat | None = None


@dataclass
class TrialCast:
    target: int
    skill_id: int
    announce_at: float
    start_at: float
    cost_at: float
    release_at: float
    facing: bytes | None
    packet: bytes
    mobile_cast: bool = False
    method_since: float = 0
    entry_jump: bool = False
    announced: bool = False
    started: bool = False
    paid: bool = False
    end_at: float | None = None
    sword_gain_at: float | None = None
    sword_cost: int = 0
    physical_percent: int | None = None
    sword_step: int = 0
    dash_branch: int = 0
    sword_targets: set[int] = field(default_factory=set)
    origin: tuple[float, float, float] | None = None
    melee_index: int = 0
    melee_lucky: bool = False
    melee_hits: int = 0
    jump_checked: bool = False
    bone_branch: bool = False
    wind_boost: bool = False
    mirror_times: tuple = ()
    lucky: bool = False
    seal_at: float | None = None
    consume_seal: bool = False
    spell_percent: int | None = None
    generation: int | None = None
    next_skill_task: BufferedSkill | None = None
    ride: RideSeat | None = None
    request_key: bytes | None = None
    motion_blocked: bool = False
    aim: GroundAim | None = None
    heal_roll: HealingRoll = field(default_factory=HealingRoll)
    critical: CriticalRoll = field(default_factory=CriticalRoll)
    critical_branch: int = 0
    cast_skip: float = 0
    soldier_actor: int = 0
    contact_end_at: float | None = None
    dispels: DispelCursor | None = None
    area_cast: AreaCast | None = None

    def select_contact(self, action, start):
        times = action.timing.start(start)
        self.critical_branch = action.slot
        self.physical_percent = int(action.method.row[32])
        self.release_at, = times.releases
        self.contact_end_at = times.ready_at
        self.end_at = None

    def finish_at(self, skill, now, impact_at):
        recovery = skill.recovery_delay(self.lucky) if self.contact_end_at is None else 0
        return rules.finish_at(now, self.contact_end_at, self.start_at, recovery, self.cast_skip, impact_at)


@dataclass(frozen=True, order=True)
class TrialImpact:
    at: float
    target: int
    skill_id: int
    generation: int
    luck: int | None = field(default=None, compare=False)
    melee_percent: int | None = field(default=None, compare=False)
    spell_percent: int | None = field(default=None, compare=False)
    soldier_marked: bool | None = field(default=None, compare=False)
    soldier_unit: Any = field(default=None, compare=False)
    source_effects: tuple[int, ...] = field(default=(), compare=False)
    stage: int = field(default=0, compare=False)
    periodic: DamageCycle | None = field(default=None, compare=False)
    knockdown: float = field(default=0, compare=False)
    launch_height: int = field(default=0, compare=False)
    dispel: StateDispel | None = field(default=None, compare=False)
    boosted: bool = field(default=False, compare=False)
    critical: CriticalRoll = field(default_factory=CriticalRoll, compare=False)
    critical_branch: int = field(default=0, compare=False)
    lucky: bool = field(default=False, compare=False)
    soldier_actor: int = field(default=0, compare=False)


@dataclass
class SummonedSoldier:
    actor: int
    expires: float
    target: tuple[int, int] | None = None
    release: float | None = None
    ready: float = 0
    marked: bool = False
    follow_distance: float = 0
    following: bool = False
    fear_walk: FearWalk | None = None
    fighting: bool = True
    special: tuple | None = None
    summon_key: int = SUMMON_SKILL
    attack_index: int = 0
    heading: int = 0
    motion: "GroundMotion | None" = None
    order: tuple | None = None
    moved: bool = False
    base_health: int = 0
    health: int = 0
    effects: dict = field(default_factory=dict)
    serial: int = 0
    loss_timers: dict = field(default_factory=dict)

    def maximum(self, combat):
        body = None
        if modifier(combat, self.effects, 1, 1):
            unit = combat.soldiers[self.summon_key][0]
            _, fight = combat.summon_profiles[unit.template]
            body = int(combat.manager.table(88).row(fight).cells[5] or 0)
        return maximum_health(combat, self.base_health, self.effects, body=body)

    def grant_effect(self, combat, group, now, seconds):
        if resists_effect(combat, self.effects, group, now):
            return False
        unit = combat.soldiers[self.summon_key][0]
        _, fight = combat.summon_profiles[unit.template]
        stats = combat.manager.table(88).row(fight).cells
        duration = state_duration(combat, group, seconds, self.effects, now,
                                  level=unit.level, base=npc_resistances(stats))
        return self._store(group, now + duration)

    def apply(self, combat, group, until):
        if resists_effect(combat, self.effects, group, 0):
            return False
        return self._store(group, until)

    def _store(self, group, until):
        used = {serial for serial, _ in self.effects.values()}
        self.serial, chosen = rules.next_serial(self.serial, used)
        if chosen is None:
            return False
        self.effects[group] = chosen, until
        return True


@dataclass
class TrialApproach:
    target: int
    generation: int
    skill_id: int
    motion: GroundMotion
    aim: GroundAim | None = None


@dataclass(frozen=True)
class SentryTarget:
    auto_id: int
    position: tuple
    size: float
    generation: int
    peer: "GatewayPeerSession"
    pet: object | None
    unit: object | None
    health: int


@dataclass(frozen=True)
class HeldTarget:
    target: SentryTarget
    group: int
    entry: tuple
    deadline: float


@dataclass(frozen=True)
class SentryProjectile:
    attack: ProjectileAction
    swing_at: float
    victim: tuple[int, ...]
    generation: int
    origin: tuple[float, float, float]
    yaw: int
    luck: int
    critical: CriticalRoll
    pet: SummonedSoldier | None
    player_auto_id: int | None = None


@dataclass
class SentryField:
    cast: AreaCast
    generation: int
    origin: tuple[float, float, float]
    yaw: int
    luck: int
    follow_source: bool
    follow_target: tuple | None
    pet: SummonedSoldier | None
    flight: SkillFlight | None = None
    probe_points: tuple = ()
    epoch: float = 0
    area_roll: tuple | None = None
    swing_at: float | None = None
    critical: CriticalRoll = field(default_factory=CriticalRoll)
    pursuit: SkillPursuit | None = None
    route_auto_id: int | None = None
    source_motion: NpcGroundMotion | None = None
    finishing: bool = False
    suspended_probe: AreaCast | None = None
    last_probe: tuple = field(init=False)
    committed_hit: tuple | None = None

    # A detached field may outlive the script's temporary choice of a player.
    script_target: tuple[tuple[int, int], int] | None = None

    def __post_init__(self):
        self.last_probe = self.origin

    @property
    def attack(self):
        return self.cast.action

    def end_at_contact(self, point, at):
        # Vanish runs phase 4 synchronously, then returns to the interrupted
        # phase-1 traversal. Both use the same per-target counts.
        self.finishing = True
        self.origin, self.probe_points = point, ()
        if self.attack.events[-1].trigger[1] != "4":
            return
        current = self.cast
        if current.pending:
            self.suspended_probe = current
        times = replace(current.times, releases=current.times.releases[:-1] + (at,), ready_at=at)
        self.cast = replace(current, times=times, cursor=len(current.action.events) - 1, pending=None)

    @property
    def due(self):
        if self.flight:
            return self.flight.due
        pulse = self.cast.times.releases[self.cast.cursor]
        return min(self.pursuit.due, pulse) if self.pursuit else pulse


@dataclass(frozen=True)
class SentryTask:
    due: float
    generation: int
    target: tuple[int, ...]
    auto_id: int
    action: AttackAction | None
    nearby: bool = False
    threat_percent: int = 0
    from_exit: bool = False
    coast: ThreatSearch | None = None
    waiting_to_cast: bool = False
    npc_target: tuple[int, int] | None = None


@dataclass
class SentryFight:
    @classmethod
    def for_summon(cls, master, spec, at):
        # Table 306[4] seeds targets once. Continuous sharing (306[17]) is unsupported.
        if spec.share_hate:
            return cls(targets=dict.fromkeys(master.targets, 10), yaw=master.yaw, ready=at)
        # Init stores trigger 6 once. Logic clears it after the first direct cast.
        return cls(yaw=master.yaw, ready=at, local_search=True, attack=spec.sentry.choices[0].action)

    # A summon adds its AutoID to the owner/session pair. A replacement
    # must not inherit an old target, threat or a pending swing.
    targets: dict[tuple[int, ...], int] = field(default_factory=dict)
    victim: tuple[int, ...] | None = None
    taunt: tuple[int, ...] | None = None
    taunt_group: int | None = None
    attack: AttackAction | None = None
    queued_attacks: deque[AttackAction] = field(default_factory=deque)
    started_at: float = 0
    projectiles: list[SentryProjectile] = field(default_factory=list)
    fields: list[SentryField] = field(default_factory=list)
    aim: tuple | None = None
    sequence: SequenceCast | BranchCast | None = None
    grasp: HeldTarget | None = None
    committed_hit: tuple | None = None
    area_cast: AreaCast | None = None
    travel: GroundMotion | None = None
    area_roll: tuple | None = None
    motion: NpcGroundMotion | None = None
    swing_at: float | None = None
    ready: float = 0
    yaw: int = 0
    luck: int = 100
    fear_walk: FearWalk | None = None
    critical: CriticalRoll = field(default_factory=CriticalRoll)
    task: SentryTask | None = None
    pending_exit: tuple[SentryTask, float | None] | None = None
    script_target: tuple[tuple[int, int], int] | None = None
    entered: bool = False
    entry_task: bool = False
    local_search: bool = False
    marker: tuple[int, tuple[int, float]] | None = None
    heal_cursor: int = 0
    expired_for_heal: dict = field(default_factory=dict)
    field_stalled: bool = False
    script_chain: bool = False
    search_npc: tuple[int, int] | None = None
    first_attacker: int | None = None

    def set_marker(self, npc, group, until):
        if group not in npc.effects:
            npc.apply_effect(group, until)
            if group in npc.effects:
                self.marker = group, npc.effects[group]

    def retire_marker(self, npc, *, expired=False):
        group, entry = self.marker
        self.marker = None
        # A dispel or a refresh by another source breaks this timer chain.
        if npc.effects.get(group) is entry:
            del npc.effects[group]
            opening = npc.sentry.opening
            if expired and group == opening.marker:
                self.set_marker(npc, opening.successor, math.inf)

    def interrupt(self, *, stop=False):
        # A method can finish dispatching before its timed units expire.
        # Keep independent units and projectiles already released.
        self.fields[:] = [effect for effect in self.fields if not effect.attack.bound_to_method]
        self.clear_attack(stop=stop)

    def clear_attack(self, *, stop=False):
        self.entry_task = False
        self.clear_stage()
        self.pending_exit = None
        self.script_chain = False
        self.search_npc = None
        self.task = None
        self.script_target = None
        self.sequence = None
        if stop:
            self.motion = None

    def drop_threat_target(self, key, effects):
        del self.targets[key]
        if key == self.taunt:
            # Selection may be deferred by a script or an active swing. Do not
            # let a returning participant inherit the abandoned lock.
            if len(key) == 3 and self.taunt_group == 5001:
                effects.pop(5001, None)
            self.taunt = self.taunt_group = None

    def select_threat_target(self, effects, now):
        # An overlapping taunt from another skill cannot extend this lock.
        effect = effects.get(self.taunt_group)
        if not self.targets:
            self.taunt = self.taunt_group = None
            raise ValueError('max() arg is an empty sequence')
        target, locked = rules.select_threat(self.targets, self.taunt, effect, now)
        if not locked:
            self.taunt = self.taunt_group = None
        return target

    def clear_stage(self):
        if self.travel is not None:
            # Interrupted before arrival. A surviving unit remains attached
            # to the source, without continuing its abandoned route.
            for effect in self.fields:
                effect.source_motion = None
        self.attack = self.swing_at = self.area_cast = self.area_roll = self.travel = self.committed_hit = None
        self.heal_cursor = 0
        self.expired_for_heal.clear()
