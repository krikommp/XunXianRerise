"""Timed combat attributes shared by players, summoned allies and NPCs."""

import math
from dataclasses import dataclass, field
from read_table import parse_int, typed_value


# A callback and an absolute poll may represent the same logical frame
# with slightly different binary timestamps.
CONTACT_EPSILON = 1e-8


@dataclass(frozen=True, slots=True)
class StateCounter:
    """A group replacement table containing only permanent state markers."""
    initial: int
    changes: tuple[tuple[int, int], ...]
    members: frozenset[int]

    @classmethod
    def read(cls, manager, group):
        root = manager.table(205).row(group).cells
        family = parse_int(root[6])
        before, after = (typed_value(v, 4) for v in root[14:16])
        if (family <= 0 or root[13] != "1" or not before or len(before) != len(after)
                or len(set(before)) != len(before) or min(*before, *after) <= 0):
            raise ValueError(f"invalid state transitions {group}")
        changes = tuple(zip(before, after))
        members = frozenset((*before, *after, group))
        initial = group
        for key in members:
            state = manager.table(205).row(key).cells
            child, = typed_value(state[3], 4)
            row = manager.table(204).row(child).cells
            if (child <= 0 or state[6] != root[6] or row[2] != "-1" and
                    not (key == group and row[2] == "-2" and key not in before + after)
                    or any(v not in ("", "0") for v in (*state[16:18], *row[3:7], *row[8:]))):
                raise ValueError(f"unsupported counter member {key}")
            if row[2] == "-2":
                initial = 0
        return cls(initial, changes, members)

    def apply(self, npc):
        current = next((key for key in self.members if key in npc.effects), None)
        result = dict(self.changes).get(current, self.initial)
        if result and result != current:
            npc.apply_effect(result, math.inf)
            if current and result in npc.effects:
                del npc.effects[current]


@dataclass(frozen=True, slots=True)
class TimedShield:
    capacity: int
    marker: int
    delay: int
    heal_percent: int

    @classmethod
    def read(cls, manager, group):
        """Fixed shield, timed visual marker, then an immediate percentage heal."""
        def state(key, *, active):
            family = manager.table(205).row(key).cells
            child, = typed_value(family[3], 4)
            row = manager.table(204).row(child).cells
            if (child <= 0 or family[13] != "1" or any(v not in ("", "0") for v in
                    (family[14], family[15], family[17], *row[8:12], *row[14:]))
                    or not active and any(v not in ("", "0") for v in row[3:5])):
                raise ValueError(f"unsupported shield stage: {key}")
            return row, parse_int(family[16] or "0")

        root, marker = state(group, active=True)
        wait, heal = state(marker, active=False)
        pulse, _ = state(heal, active=False)
        trait = manager.table(203).row(parse_int(root[3])).cells
        duration, amount, delay, percent = map(parse_int, (root[2], root[4], wait[2], pulse[13]))
        if (len({group, marker, heal}) != 3 or min(duration, amount, delay, percent) <= 0
                or trait[13] != "1" or any(v not in ("", "0") for v in
                    (*trait[2:13], *trait[14:], *root[12:14], *wait[12:14]))
                or pulse[2] != "-2" or pulse[12] != "1" or percent > 100):
            raise ValueError(f"unsupported shield effect: {group}")
        # -2 goes through PushToDeleteList, not the timed DelState transition.
        return duration, cls(amount, marker, delay, percent)


@dataclass(frozen=True)
class SelfState:
    group: int
    seconds: float
    interval: int
    amount: int
    attribute_child: int = 0
    shield: TimedShield | None = None
    percent: bool = False
    on_delete: "SelfState | None" = None
    stamina_percent: int = 0
    on_tick: "SelfState | None" = None

    @classmethod
    def initial(cls, manager, group):
        """Permanent NPC states may include a short, purely visual child."""
        family = manager.table(205).row(group).cells
        keys = typed_value(family[3], 4)
        # Column 13 only enables the paired substitutions in 14/15.
        # With both lists empty there is no state to transform.
        if (not keys or family[13] not in ("", "0", "1")
                or any(v not in ("", "0") for v in family[14:18])):
            raise ValueError(f"unsupported initial state {group}")
        permanent = False
        interval = stamina = attribute = healing = 0
        percent = False
        generated = None
        for key in keys:
            row = manager.table(204).row(key).cells
            duration = parse_int(row[2] or "0")
            if duration > 0 and all(v in ("", "0", "*") for v in (*row[3:5], *row[8:])):
                continue
            if duration != -1 or any(v not in ("", "0", "*") for v in (row[9], *row[14:16], *row[17:])):
                raise ValueError(f"unsupported initial child {key}")
            permanent = True
            if row[3] not in ("", "0"):
                manager.table(203).row(parse_int(row[3]))
            if row[8] not in ("", "0"):
                attribute = cls.read(manager, group).attribute_child
            period, successor, hp, gain = (parse_int(row[i] or "0") for i in (10, 11, 13, 16))
            if not (period or successor or hp or gain):
                continue
            if (interval or period <= 0 or gain < 0 or (gain and row[12] != "1")
                    or hp < 0 or (hp and (successor or gain or row[12] not in ("", "0", "1")))):
                raise ValueError(f"unsupported initial cycle {key}")
            interval, stamina, healing, percent = period, gain, hp, row[12] == "1"
            if successor:
                generated = cls.generated_heal(manager, successor)
        if not permanent:
            raise ValueError(f"missing permanent child {group}")
        return cls(group, math.inf, interval, healing, attribute, percent=bool(healing and percent),
                   stamina_percent=stamina, on_tick=generated)

    @classmethod
    def attribute_then_heal(cls, manager, group):
        """One permanent attribute child followed by an immediate HP gain."""
        family = manager.table(205).row(group).cells
        first, last = typed_value(family[3], 4)
        buff, heal = (manager.table(204).row(k).cells for k in (first, last))
        values = typed_value(buff[8], 4)
        pairs = list(zip(values[::3], values[1::3]))
        if (family[4] != "19" or buff[2] != "-1" or heal[2] != "-2"
                or not values or len(values) % 3 or len(pairs) != len(set(pairs))
                or not set(pairs) <= {(1, 4), (0, 45), (0, 46)}
                or min(values[2::3]) <= 0 or heal[12] not in ("", "0", "1")
                or any(v not in ("", "0", "*") for v in (*family[5:9], *family[10:21], *family[23:],
                          *buff[3:7], *buff[9:], *heal[3:7], *heal[8:12], *heal[14:]))):
            raise ValueError(f"unsupported attribute and heal children {group}")
        amount = parse_int(heal[13])
        if amount <= 0:
            raise ValueError(f"invalid heal {last}")
        return cls(group, math.inf, 0, amount, attribute_child=first, percent=heal[12] == "1")

    @classmethod
    def generated_heal(cls, manager, group):
        # TriggerOnce applies the attributes. An interval of zero triggers
        # the HP change immediately, independently of the attribute lifetime.
        family = manager.table(205).row(group).cells
        key, = typed_value(family[3], 4)
        row = manager.table(204).row(key).cells
        seconds, amount = (parse_int(row[i] or "0") for i in (2, 13))
        values = typed_value(row[8], 4) if row[8] else ()
        if (seconds <= 0 or amount <= 0 or row[12] != "1"
                or any(v not in ("", "0", "*") for v in (*family[5:9], *family[13:18],
                                                           *row[3:5], *row[9:12], *row[14:]))
                or len(values) % 3 or not set(zip(values[::3], values[1::3])) <= {(1, 15), (1, 16)}):
            raise ValueError(f"unsupported generated state {group}")
        return cls(group, seconds, 0, amount, key if values else 0, percent=True)

    def recovered(self, maximum):
        return state_recovery(maximum, self.amount, self.percent)

    @classmethod
    def recovery_chain(cls, manager, group):
        # s_delboss.StateGroup_Del maps 3388 -> 3387 -> 3386. Trigger is
        # empty. Compile the whole dependency, including all removal stages.
        if group != 3388:
            raise ValueError(f"unsupported recovery entry {group}")
        lower = None
        for tier, key in enumerate((3386, 3387, 3388), 1):
            family = manager.table(205).row(key).cells
            script = parse_int(family[17] or "0")
            if (not script or manager.table(149).row(script).cells[2] != "s_delboss"
                    or family[6:8] != ("3386", str(tier)) or family[13] != "1"
                    or family[16] not in ("", "0") or tier > 1 and any(family[14:16])):
                raise ValueError(f"unsupported recovery family {key}")
            child, = typed_value(family[3], 4)
            row = manager.table(204).row(child).cells
            duration, period, hp = (parse_int(row[i] or "0") for i in (2, 10, 13))
            if (not 0 < period <= duration or hp <= 0 or row[12] != "1"
                    or any(v not in ("", "0") for i, v in enumerate(row) if i not in (0, 1, 2, 10, 12, 13))):
                raise ValueError(f"unsupported periodic recovery {child}")
            lower = cls(key, duration, period, hp, percent=True, on_delete=lower)
        return lower

    @classmethod
    def shared_timer(cls, manager, group):
        """A group timer owns one zero-duration payload and optional visual children."""
        family = manager.table(205).row(group).cells
        if any(v not in ("", "0", "*") for v in (*family[5:9], *family[10:])):
            raise ValueError(f"unsupported shared timer family {group}")
        timer = payload = None
        for key in typed_value(family[3], 4):
            row = manager.table(204).row(key).cells
            if any(v not in ("", "0", "*") for i, v in enumerate(row)
                   if i not in (0, 1, 2, 5, 6, 7, 8, 10, 13)):
                raise ValueError(f"unsupported shared timer child {key}")
            duration = parse_int(row[2] or "0")
            if any(row[i] not in ("", "0") for i in (8, 10, 13)):
                if duration or payload is not None:
                    raise ValueError(f"ambiguous timed state {group}")
                payload = key, row
            elif duration:
                if duration < 0 or timer is not None:
                    raise ValueError(f"ambiguous timer {group}")
                timer = duration
        if not timer or not payload:
            raise ValueError(f"missing payload or clock {group}")
        key, row = payload
        interval, amount = (parse_int(row[i] or "0") for i in (10, 13))
        if row[8] in ("", "0") and 0 < interval <= timer and amount > 0:
            return cls(group, timer, interval, amount)
        if not interval and not amount and row[8] not in ("", "0"):
            values = typed_value(row[8], 4)
            pairs = list(zip(values[::3], values[1::3]))
            if (values and len(values) % 3 == 0 and len(set(pairs)) == len(pairs)
                    and set(pairs) <= {(1, 38), (1, 39), (1, 20)}):
                return cls(group, timer, 0, 0, attribute_child=key)
        raise ValueError(f"unsupported timed payload {key}")

    @classmethod
    def timed_traits(cls, manager, group, cap=None):
        """One positive group timer and passive children without their own clock."""
        family = manager.table(205).row(group).cells
        if cap is None:
            # A displayed self buff can carry its own icon and a visual
            # trait on the timer. No script or other expiry action.
            columns = (*family[5:9], *family[10:22], *family[23:])
            valid = family[4] == "19"
        else:
            columns = (*family[5:22], *family[23:])
            valid = cap > 0 and family[4] == "-1"
        if not valid or any(v not in ("", "0", "*") for v in columns):
            raise ValueError(f"unsupported timed trait family {group}")
        timers = []
        traits = 0
        for key in typed_value(family[3], 4):
            row = manager.table(204).row(key).cells
            seconds, base = (parse_int(row[i] or "0") for i in (2, 3))
            if any(v not in ("", "0", "*") for v in (row[4], *row[8:])):
                raise ValueError(f"unsupported timed trait child {key}")
            if seconds > 0 and (base == 0 or cap is None and base > 0):
                if base:
                    data = manager.table(203).row(base).cells
                    if any(v not in ("", "0") for i, v in enumerate(data) if i >= 2 and i not in (30, 38)):
                        raise ValueError(f"unsupported timer trait {base}")
                timers.append(seconds)
            elif not seconds and base > 0:
                data = manager.table(203).row(base).cells
                if any(v not in ("", "0") for i, v in enumerate(data) if i >= 2 and i not in (4, 5, 6, 29, 31)):
                    raise ValueError(f"unsupported timed trait {base}")
                traits += 1
            else:
                raise ValueError(f"unsupported trait duration {key}")
        if len(timers) != 1 or not traits:
            raise ValueError(f"missing shared timer or passive traits {group}")
        return cls(group, timers[0] if cap is None else min(cap, timers[0]), 0, 0)

    @classmethod
    def read(cls, manager, group):
        family = manager.table(205).row(group).cells
        children = typed_value(family[3], 4) if family[3] else ()
        if (not children or min(children) <= 0 or any(v not in ("", "0") for v in family[13:18])):
            raise ValueError(f"unsupported self-state family {group}")
        if len(children) == 1:
            row = manager.table(204).row(children[0]).cells
            # A permanent marker may carry only its visual unit. No
            # periodic, attribute or script payload may be discarded.
            visual = family[4] == "19" and parse_int(row[5] or "0") > 0
            hidden = family[4] == "-1" and row[5] in ("", "0") and family[21] in ("", "0") and family[22] == "1"
            if ((visual or hidden) and row[2] == "-1"
                    and all(v in ("", "0", "*") for v in (*family[5:9], *family[10:21], *family[23:],
                                                             row[3], row[4], row[6], *row[8:]))):
                return cls(group, math.inf, 0, 0)
            if row[12] == "1" and row[16] not in ("", "0"):
                seconds, interval, hp, stamina = (parse_int(row[i] or "0") for i in (2, 10, 13, 16))
                if (not 0 < interval <= seconds or min(hp, stamina) <= 0
                        or any(v not in ("", "0") for i, v in enumerate(row)
                               if i not in (0, 1, 2, 5, 6, 7, 10, 12, 13, 16))):
                    raise ValueError(f"unsupported paired recovery {group}")
                return cls(group, seconds, interval, hp, percent=True, stamina_percent=stamina)
        durations = set()
        interval = amount = attribute_child = 0
        for key in children:
            row = manager.table(204).row(key).cells
            duration, base, period, hp = (parse_int(row[i] or "0") for i in (2, 3, 10, 13))
            if row[8] not in ("", "0"):
                values = typed_value(row[8], 4)
                supported = {(0, 14), (0, 15), (0, 16), (0, 22), (0, 29), (0, 45), (0, 46),
                             (1, 14), (1, 15), (1, 16), (1, 28), (1, 36), (1, 38)}
                pairs = list(zip(values[::3], values[1::3]))
                if (len(children) != 1 or not values or len(values) % 3 or len(set(pairs)) != len(pairs)
                        or not set(pairs) <= supported):
                    raise ValueError(f"unsupported self-state attributes {key}")
                attribute_child = key
            # Column 12 is the percentage mode of a resource pulse. It
            # does not change a pure attribute state's column 8 values.
            if (duration < -1 or not duration or base < 0 or not (base or hp or attribute_child)
                    or row[12] not in ("", "0") and (row[12] != "1" or period or hp or not attribute_child)
                    or any(v not in ("", "0") for i, v in enumerate(row)
                           if i not in (0, 1, 2, 3, 5, 6, 7, 8, 10, 12, 13))):
                raise ValueError(f"unsupported self-state child {key}")
            if base:
                traits = manager.table(203).row(base).cells
                speed_only = (traits[26] == "1" and row[8].startswith("1*28*")
                              and len(typed_value(row[8], 4)) == 3
                              and all(v in ("", "0") for i, v in enumerate(traits) if i >= 2 and i != 26))
                if not speed_only and any(v not in ("", "0") for i, v in enumerate(traits)
                                          if i not in (0, 1, 4, 5, 6, 29, 30, 31)):
                    raise ValueError(f"unsupported self-state trait {base}")
            if period or hp:
                if interval or not (0 < period <= duration and hp > 0):
                    raise ValueError(f"unsupported recovery {key}")
                interval, amount = period, hp
            durations.add(duration)
        if len(durations) != 1:
            raise ValueError(f"mixed self-state durations {group}")
        duration, = durations
        return cls(group, math.inf if duration == -1 else duration, interval, amount, attribute_child)


@dataclass(frozen=True)
class VitalLoss:
    """Table 204 fixed or percentage losses from independent resource columns."""
    interval: int
    health: int
    mana: int
    stamina: int
    percent: bool
    control: bool

    @classmethod
    def read(cls, manager, child):
        interval = parse_int(child[10] or "0")
        life, mana, stamina = (-parse_int(child[i] or "0") for i in (13, 14, 16))
        # TriggerCycle processes HP, MP and stamina independently. A pure
        # resource debit never enters DealDamage or incurs its stamina cost.
        if (interval <= 0 or min(life, mana, stamina) < 0 or not (life or mana or stamina)
                or child[12] not in ("", "0", "1")
                or any(v not in ("", "0", "*") for v in
                       (child[4], child[9], child[11], child[15], *child[17:]))):
            raise ValueError(f"unsupported periodic loss: {child[1]}")
        control = False
        trait = parse_int(child[3] or "0")
        if trait:
            base = manager.table(203).row(trait).cells
            control = bool(parse_int(base[7] or "0") and parse_int(base[8] or "0"))
            # Full freezes can reject direct hits while the group's own
            # scheduled losses continue through TriggerCycle.
            allowed = (6, 7, 8, 9, 28, 30, 31) if control else (30,)
            if not control and len(base) > 26 and base[26] == "1" and child[8].startswith("1*28*-"):
                allowed = (*allowed, 26)
            if not control and len(base) > 17 and base[17] == "-1":
                allowed = (*allowed, 17)
            if any(v not in ("", "0") for i, v in enumerate(base) if i >= 4 and i not in allowed):
                raise ValueError(f"unsupported periodic trait: {trait}")
        return cls(interval, life, mana, stamina, child[12] == "1", control)

    def amounts(self, hp, mp, stamina):
        from skill_runtime import as_f32

        def amount(value, maximum):
            # SafeGetInt is stored in a float, then the percentage result
            # is stored again before conversion to an integer toward zero.
            value = as_f32(value)
            return int(as_f32(value * maximum / 100)) if self.percent else int(value)

        return amount(self.health, hp), amount(self.mana, mp), amount(self.stamina, stamina)


@dataclass(frozen=True, slots=True)
class ContactLoss:
    """Scripted collision requiring an enemy in a specified state (table 608)."""
    required: int
    group: int
    loss: VitalLoss

    @classmethod
    def read(cls, manager, event):
        script, key = map(parse_int, event[4:6])
        if (event[1:4] != ("2", "20012", "0") or any(v not in ("", "0") for v in event[6:])
                or manager.table(149).row(script).cells[2] != "m_jinengfujia"):
            raise ValueError(f"unsupported collision script {event[0]}")
        row = manager.table(608).row(key).cells
        required, group = parse_int(row[4]), parse_int(row[9])
        if (row[2] != "2" or row[8] != "100" or not 0 < required <= 65535 or not 0 < group <= 65535
                or any(v not in ("", "0") for v in (row[3], *row[5:8], *row[10:]))):
            raise ValueError(f"unsupported conditional state {key}")
        manager.table(205).row(required)
        family = manager.table(205).row(group).cells
        child, = typed_value(family[3], 4)
        data = manager.table(204).row(child).cells
        amount = -parse_int(data[13])
        if (amount <= 0 or family[4] != "-1" or data[2] != "-2"
                or any(v not in ("", "0", "*") for v in
                       (*family[5:22], *family[23:], *data[3:7], *data[8:13], *data[14:]))):
            raise ValueError(f"unsupported collision state {group}")
        return cls(required, group, VitalLoss(0, amount, 0, 0, False, False))

    def applies(self, combat, source, destination, active, at):
        if active.get(self.required, (0, 0))[1] <= at or resists_effect(combat, active, self.group, at):
            return False
        enemies = combat.manager.table(92).row(source).cells[2]
        return bool(enemies) and destination in typed_value(enemies, 4)


@dataclass(frozen=True, slots=True)
class AreaCountdown:
    """A scene script starts a periodic state which renews on natural expiry."""
    area: int
    group: int
    duration: int
    pulse: VitalLoss

    @classmethod
    def read(cls, manager, script):
        # fb_linggu.h supplies the script constants. Resolve the actual
        # duration, resource and cycle from the group and its child.
        if script[2] != "m_start_fight" or script[26] != "1":
            raise ValueError(f"unsupported area timer script {script[0]}")
        return cls.judgment(manager)

    @classmethod
    def judgment(cls, manager):
        group = 4023
        family = manager.table(205).row(group).cells
        child, = typed_value(family[3], 4)
        row = manager.table(204).row(child).cells
        duration = parse_int(row[2])
        pulse = VitalLoss.read(manager, row)
        if (family[4] != "9" or family[16] != str(group) or pulse.interval != duration
                or not pulse.health or pulse.mana or pulse.stamina or row[3] not in ("", "0")
                or any(v not in ("", "0", "*") for v in
                       (*family[5:9], *family[14:16], *family[17:21], *family[23:], row[8]))):
            raise ValueError("unsupported judgment timer")
        return cls(952, group, duration, pulse)


@dataclass(frozen=True, slots=True)
class CountdownReduction:
    """StateGroup_Add in fb_linggu/st_decrease_lefttime.c."""
    countdown: AreaCountdown
    seconds: int
    expiry_group: int
    losses: tuple[VitalLoss, ...]

    @classmethod
    def read(cls, manager, family, child):
        script = manager.table(149).row(parse_int(family[17])).cells
        if (script[2] != "st_decrease_lefttime" or script[47] != "1"
                or family[4] != "-1" or child[2] != "-2"
                or any(v not in ("", "0", "*") for v in
                       (*family[5:9], *family[10:17], *family[18:21], *family[23:], *child[3:6], *child[8:]))):
            raise ValueError(f"unsupported countdown callback: {family[1]}")
        expiry = 4024
        end = manager.table(205).row(expiry).cells
        losses = []
        for key in typed_value(end[3], 4):
            row = manager.table(204).row(key).cells
            if (row[2] != "-2" or row[12] != "1" or parse_int(row[13]) >= 0
                    or any(v not in ("", "0", "*") for v in (*row[3:6], *row[8:12], *row[14:]))):
                raise ValueError(f"unsupported countdown payload: {key}")
            losses.append(VitalLoss(0, -parse_int(row[13]), 0, 0, True, False))
        if (not losses or end[4] != "-1" or any(v not in ("", "0", "*") for v in
                                               (*end[5:9], *end[13:21], *end[23:]))):
            raise ValueError(f"unsupported countdown expiry: {expiry}")
        # DelStateTime compares and subtracts 5 despite the 15s tooltip.
        return cls(AreaCountdown.judgment(manager), 5, expiry, tuple(losses))

    def remaining(self, deadline, at):
        # GetRemainderTime subtracts the truncated elapsed seconds.
        if not at < deadline <= at + self.countdown.duration + CONTACT_EPSILON:
            return None
        left = math.ceil(deadline - at - CONTACT_EPSILON)
        return max(0, left - self.seconds) if left > 0 else None


@dataclass
class LossTimer:
    loss: VitalLoss | None
    # None denotes an already triggered, one-shot loss waiting for packet
    # space. It has no active state instance to expire or replace.
    entry: tuple | None
    due: float
    expiry: tuple[tuple[int, int], VitalLoss] | None = None
    end_control: tuple[int, int] | None = None
    successor: "AttributeStack | None" = None
    renewal: AreaCountdown | None = None

    def schedule(self, at):
        if (self.expiry or self.end_control) and (not self.loss or at > self.entry[1] + CONTACT_EPSILON):
            # A shortened timer may end between two pulses.
            self.loss = None
            self.due = self.entry[1]
        else:
            self.due = at


def expiry_loss(manager, group, *, periodic_root=None):
    """A timed marker followed by one instantaneous health loss."""
    def stage(key):
        row = manager.table(205).row(key).cells
        if periodic_root:
            # Visible successors retain the original category and icon.
            if (row[4] != "3" or row[9] != periodic_root[9] or row[22] not in ("", "0", "1")
                    or any(v not in ("", "0", "*") for v in (*row[5:9], *row[10:16], row[21], *row[23:]))):
                raise ValueError(f"unsupported periodic successor: {key}")
        elif row[4] != "-1":
            raise ValueError(f"expected hidden expiry state: {key}")
        if (row[18] not in ("", "0", "1")
                or any(row[i] not in ("", "0", "*") for i in (5, 6, 14, 15, 17, 19, 20, 23, 24, 25, 26, 28))):
            raise ValueError(f"unsupported expiry state: {key}")
        child, = typed_value(row[3], 4)
        return row, manager.table(204).row(child).cells

    marker, timer = stage(group)
    seconds = parse_int(timer[2] or "0")
    if (seconds <= 0 or not marker[16] or any(v not in ("", "0", "*") for v in (*timer[3:5], *timer[8:]))):
        raise ValueError(f"unsupported expiry marker: {group}")
    end, instant = stage(parse_int(marker[16]))
    damage = -parse_int(instant[13] or "0")
    if (end[16] not in ("", "0") or instant[2] != "-2" or damage <= 0 or instant[12] not in ("", "0", "1")
            or any(v not in ("", "0", "*") for v in (*instant[3:5], *instant[8:12], *instant[14:]))):
        raise ValueError(f"unsupported expiry loss: {group}")
    return (group, seconds), VitalLoss(0, damage, 0, 0, instant[12] == "1", False)


def next_loss(timers, active, now):
    """Return the earliest due pulse. A reused 1..100 serial is not the same state instance."""
    earliest = None
    for group, timer in tuple(timers.items()):
        if timer.entry is not None and (active.get(group) is not timer.entry or timer.due > timer.entry[1] + CONTACT_EPSILON):
            del timers[group]
        elif timer.due <= now + CONTACT_EPSILON and (earliest is None or timer.due < earliest[1].due - CONTACT_EPSILON):
            earliest = group, timer
    return earliest


@dataclass(frozen=True)
class CombatEffect:
    group: int
    family: int
    duration: int
    modifiers: dict
    direct_healing: int = 0
    immune_categories: tuple[int, ...] = ()
    loss: VitalLoss | None = None


def _effect(group, family, child, duration=None, immune_categories=(), *, loss=None):
    values = typed_value(child[8], 4) if child[8] else []
    modifiers = {(kind, attr): value for kind, attr, value in
                 zip(values[::3], values[1::3], values[2::3], strict=True)}
    healing = parse_int(child[4]) if child[3] == "1454" else 0
    return CombatEffect(group, parse_int(family[6] or "0") or group,
                        parse_int(child[2]) if duration is None else duration, modifiers, healing, immune_categories, loss)


def taunt_child(manager, group):
    """Resolve a pure timed taunt. Target selection belongs to the recipient."""
    family = manager.table(205).row(group).cells
    child = manager.table(204).row(parse_int(family[3])).cells
    # state_data[5] is a particle ID, not a second behavioral trait.
    trait = manager.table(203).row(parse_int(child[3])).cells
    if (trait[20] != '1' or any(v not in ('', '0') for v in (*trait[2:20], *trait[21:]))
            or parse_int(child[2]) <= 0 or child[4] not in ('', '0')
            or any(v not in ('', '0') for v in child[8:])):
        raise ValueError(f'unsupported taunt child: {group}')
    return child


def register_effect(combat, group, child, duration=None, *, immune_categories=()):
    family = combat.manager.table(205).row(group).cells
    effect = _effect(group, family, child, duration, immune_categories)
    combat.effects_by_group[group] = effect
    return effect


def timed_hit_child(manager, family):
    """Resolve one timer and its payload, including a separate control trait."""
    ids = typed_value(family[3], 4)
    children = manager.table(204)
    if len(ids) == 1:
        return children.row(ids[0]).cells
    if len(ids) == 2:
        effect, timer = (children.row(i).cells for i in ids)
        for payload, clock in ((effect, timer), (timer, effect)):
            # Table 204 columns 6 and 7 are tooltip text and comments.
            # A duration-zero payload shares the group's positive timer.
            if (payload[2] in ("", "0") and parse_int(clock[2] or "0") > 0
                    and all(v in ("", "0", "*") for v in (*clock[3:6], *clock[8:]))):
                return (*payload[:2], clock[2], *payload[3:])
        # A pure trait with no independent lifetime applies for the timed
        # loss's full duration. Keep the original family for live trait reads.
        for loss, trait in ((effect, timer), (timer, effect)):
            if (parse_int(loss[2] or "0") > 0 and loss[3] in ("", "0")
                    and parse_int(loss[10] or "0") > 0 and parse_int(loss[13] or "0") < 0
                    and trait[2] in ("", "0") and parse_int(trait[3] or "0") > 0
                    and all(v in ("", "0", "*") for v in trait[4:])):
                return (*loss[:3], trait[3], *loss[4:])
    raise ValueError(f"unsupported hit state children: {family[1]}/{family[3]}")


@dataclass(frozen=True)
class AttributeStack:
    """Table 205 transitions for timed marks, stats and received healing."""
    first: CombatEffect
    transitions: dict
    family: int
    priority: int
    expiry: tuple[tuple[int, int], VitalLoss] | None = None
    end_control: tuple[int, int] | None = None
    on_expiry: dict[int, "AttributeStack"] = field(default_factory=dict)

    @classmethod
    def health_penalty(cls, manager, group):
        """One timed maximum-HP reduction applied outside the hit slots."""
        family = manager.table(205).row(group).cells
        child = timed_hit_child(manager, family)
        effect = _effect(group, family, child)
        if (family[4] != "9" or effect.duration <= 0
                or any(v not in ("", "0", "*") for v in (
                    *family[5:9], *family[10:21], *family[23:], *child[3:5], *child[9:]))
                or len(typed_value(child[8], 4)) != 3
                or not -10000 < effect.modifiers.get((1, 4), 0) < 0):
            raise ValueError(f"unsupported health penalty: {group}")
        return cls(effect, {}, 0, 0)

    @classmethod
    def read(cls, manager, group, *, periodic=False, timed_end=False, end_control=None):
        groups = manager.table(205)
        root = groups.row(group).cells
        expiry = None
        # Category 4 may combine a hit-driven replacement table with
        # an independent, same-family successor on natural expiry.
        linked = (timed_end and not periodic and root[4] == "4" and parse_int(root[6] or "0") > 0)
        if end_control:
            if root[14] or root[15] or root[16] != str(end_control[0]):
                raise ValueError(f"unsupported timed control: {group}")
        elif timed_end and not linked and root[16] not in ("", "0", "*") and not (root[14] or root[15]):
            expiry = expiry_loss(manager, parse_int(root[16]), periodic_root=root if periodic else None)

        def read_layer(key):
            row = groups.row(key).cells
            child = timed_hit_child(manager, row)
            healing = child[3] == "1454"
            attack_restriction = False
            loss = VitalLoss.read(manager, child) if periodic else None
            if not loss and healing:
                base = manager.table(203).row(1454).cells
                if (base[16] != "1" or not child[4] or child[8]
                        or any(v not in ("", "0") for i, v in enumerate(base) if i >= 4 and i != 16)):
                    raise ValueError(f"unsupported received healing: {key}")
            elif not loss and child[3] not in ("", "0") and child[8]:
                base = manager.table(203).row(parse_int(child[3])).cells
                # The speed trait itself does not root or interrupt the recipient.
                if (child[4] not in ("", "0") or base[26] != "1"
                        or any(v not in ("", "0") for i, v in enumerate(base) if i >= 2 and i not in (26, 30))
                        or not child[8].startswith("1*28*-")):
                    raise ValueError(f"unsupported movement trait: {key}")
            elif not loss and child[3] not in ("", "0") and timed_end:
                # Trait 34 restricts a skill bit, trait 20 adds a separate
                # damage instance. Neither is a hard stop on movement.
                base = manager.table(203).row(parse_int(child[3])).cells
                traits = {i for i, v in enumerate(base) if i >= 4 and v not in ("", "0")}
                self_immune = traits == {17} and base[17] == "-1" and child[4] in ("", "0")
                # Traits 0/1 are checked at TestUseSkill. A timer with only
                # those traits does not interrupt or immobilize the target.
                attack_restriction = (not traits and child[4] in ("", "0")
                                      and any(v == "1" for v in base[2:4])
                                      and all(v in ("", "0", "1") for v in base[2:4]))
                if (not self_immune and not attack_restriction and (not traits & {22, 36} or traits - {22, 30, 36})
                        or (36 in traits and not 0 < parse_int(child[4] or base[36]) < 31)
                        or (22 in traits and parse_int(child[4] or base[22]) <= 0)):
                    raise ValueError(f"unsupported passive hit trait: {key}")
            elif not loss and (child[3] not in ("", "0") or child[4] not in ("", "0")):
                raise ValueError(f"unsupported mark or stat trait: {key}")
            # No per-source instances, delayed replacements,
            # or extra state traits. Each layer must be executable by itself.
            hidden_loss = (loss and child[3] not in ("", "0") and not child[8]
                           and manager.table(203).row(parse_int(child[3])).cells[17] == "-1")
            # An invisible periodic loss can advance through the same
            # family priority and replacement rules as a visible one.
            if (loss and row[4] == "-1" and root[14] and root[15] and row[13] == "1"
                    and row[6] == str(group) and parse_int(row[7]) > 0
                    and (key == group or not (row[14] or row[15]))
                    and all(v in ("", "0", "*") for v in (
                        row[8], row[11], row[12], *row[16:22], *row[23:], *child[3:6], child[8]))):
                hidden_loss = True
            # An invisible timer can mark a target for a later search.
            # Do not accept a script, modifier or expiry payload as a marker.
            marker = (timed_end and not periodic and not expiry and row[4] == "-1"
                      and all(v in ("", "0", "1", "*") for v in row[21:23])
                      and all(v in ("", "0", "*") for v in (*row[5:12], *row[13:21], *row[23:],
                                                            *child[3:7], *child[8:])))
            # Hidden damage-taken stacks still participate in the next
            # hit. The group maps each old layer to one replacement.
            hidden_rate = (timed_end and not periodic and row[4] == "-1" and root[14] and root[15]
                           and row[13] == "1" and row[6] == str(group) and row[22] in ("", "0", "1")
                           and (key == group or not (row[14] or row[15]))
                           and all(v in ("", "0", "*") for v in (
                               row[8], row[11], row[12], *row[16:22], *row[23:], *child[3:6], *child[9:]))
                           and child[8].startswith("1*36*") and len(typed_value(child[8], 4)) == 3)
            if (row[4] != root[4] or row[5] not in ("", "0") or row[6] != root[6]
                    # Column 18 only controls offline time. Online timers
                    # use the same duration regardless of that flag.
                    or row[18] not in ("", "0", "1", "*")
                    or (not linked and not expiry and not end_control and row[16] not in ("", "0", "*"))
                    or any(row[i] not in ("", "0", "*") for i in (17, 19))
                    or (not loss and any(v not in ("", "0", "*") for v in child[9:]))
                    or parse_int(child[2] or "0") <= 0
                    or (row[4] == "-1" and not hidden_loss and not end_control and not marker
                        and not hidden_rate and not attack_restriction)):
                raise ValueError(f"unsupported stat layer: {key}")
            effect = _effect(key, row, child, loss=loss)
            supported = {(0, 15), (1, 15), (0, 16), (0, 22), (1, 21), (1, 28), (0, 29), (1, 29),
                         (0, 31), (1, 31), (1, 36), (1, 38), (1, 39), (0, 45), (0, 46), (1, 65), (1, 70)}
            # Four base stats share the same ratio operation. Do not let
            # an unhandled stat slot disappear inside a partially read layer.
            supported.update((1, i) for i in range(4))
            if (not effect.modifiers.keys() <= supported
                    or (child[8] and len(effect.modifiers) * 3 != len(typed_value(child[8], 4)))):
                raise ValueError(f"unsupported stat modifiers: {key}")
            return effect

        first = read_layer(group)
        transitions = {}
        if root[14] or root[15]:
            if parse_int(root[13] or "0") <= 0:
                raise ValueError(f"disabled stack rule: {group}")
            for previous, target in zip(typed_value(root[14], 4), typed_value(root[15], 4), strict=True):
                if previous in transitions or parse_int(groups.row(previous).cells[13] or "0") <= 0:
                    raise ValueError(f"invalid stack rule: {group}/{previous}")
                layer = read_layer(target)
                if periodic and layer.loss.control != first.loss.control:
                    raise ValueError(f"inconsistent periodic control: {target}")
                transitions[previous] = layer
        family = parse_int(root[6] or "0")
        on_expiry = {}
        if linked:
            for start in (first, *transitions.values()):
                current = start
                path = []
                visited = set()
                while current.group not in on_expiry:
                    row = groups.row(current.group).cells
                    if row[16] in ("", "0", "*"):
                        break
                    if current.group in visited:
                        raise ValueError(f"cyclic expiry chain: {current.group}")
                    visited.add(current.group)
                    successor = read_layer(parse_int(row[16]))
                    # When both mechanisms coexist, support decay back
                    # along a declared hit upgrade, not an unrelated tier.
                    if ((transitions and transitions.get(successor.group) != current)
                            or not current.modifiers or successor.modifiers.keys() != current.modifiers.keys()
                            or any(i in (2, 3) and kind == 1 for kind, i in successor.modifiers)
                            or any(v not in ("", "0", "*") for v in (row[20], *row[23:]))):
                        raise ValueError(f"unsupported expiry attributes: {current.group}")
                    path.append((current.group, successor))
                    current = successor
                # Expiry adds the specified group directly. Do not replay
                # the original hit chance or its stacking table.
                for source, effect in reversed(path):
                    priority = parse_int(groups.row(effect.group).cells[7] or "0")
                    tail = {effect.group: on_expiry[effect.group]} if effect.group in on_expiry else {}
                    on_expiry[source] = cls(effect, {}, family, priority, on_expiry=tail)
        return cls(first, transitions, family, parse_int(root[7] or "0"), expiry, end_control, on_expiry)

    def select(self, manager, active, at):
        """Resolve without mutating the previous layer until the new state is accepted."""
        live = sorted(live_effects(active, at))
        expired = tuple(g for g in self.transitions if g in active and active[g][1] <= at)
        for group in live:
            if group in self.transitions:
                return self.transitions[group], (*expired, group)
        if self.family:
            for group in live:
                try:
                    row = manager.table(205).row(group).cells
                except KeyError:
                    continue  # Runtime-only states have no table family.
                if parse_int(row[6] or "0") == self.family:
                    if parse_int(row[7] or "0") > self.priority:
                        return None
                    return self.first, (*expired, group)
        return self.first, expired

    def apply(self, combat, active, at, grant, *, timers=None):
        """Grant with recipient-specific immunity, duration and serial allocation."""
        choice = self.select(combat.manager, active, at)
        if choice is None:
            return False
        effect, previous = choice
        successor = self.on_expiry.get(effect.group)
        if (effect.loss or self.expiry or self.end_control or successor) and timers is None:
            raise ValueError("periodic effect requires recipient timers")
        if not grant(effect.group, effect.duration):
            return False
        combat.effects_by_group.setdefault(effect.group, effect)
        for old in previous:
            if old != effect.group:
                del active[old]
                if timers is not None:
                    timers.pop(old, None)
        if effect.loss or self.expiry or self.end_control or successor:
            entry = active[effect.group]
            timer = LossTimer(effect.loss, entry, entry[1], expiry=self.expiry, end_control=self.end_control,
                              successor=successor)
            if effect.loss:
                timer.schedule(at + effect.loss.interval)
            timers[effect.group] = timer
        return True


def live_effects(active, at):
    """Drop stale modifiers from a scheduled contact even before the next expiry poll."""
    deadline = at + CONTACT_EPSILON
    return {group: entry for group, entry in active.items() if entry[1] > deadline}


def incoming_bonus(combat, defending, attacking, initial=0):
    """Combine the recipient's vulnerability and source's output in hit order."""
    value = initial
    for active, attr in ((defending, 36), (defending, 70), (attacking, 38)):
        value += (10000 + value) * modifier(combat, active, 1, attr) // 10000
    return value


def modifier(combat, active, kind, attr):
    states = getattr(combat, "effects_by_group", {})
    return sum(states[g].modifiers.get((kind, attr), 0) for g in active if g in states)


def adjusted_mana_cost(combat, states, cost):
    """GetMethodCostData applies both rates only above the one-point threshold."""
    if cost <= 1:
        return cost
    from skill_runtime import as_f32
    base = as_f32(cost + modifier(combat, states, 0, 31))
    first = as_f32(base * as_f32(1 + modifier(combat, states, 1, 31) / 10000))
    return max(1, int(first * as_f32(1 + modifier(combat, states, 1, 65) / 10000)))


def movement_factor(combat, active, now=None, *, extra=0):
    """Sum fight attribute 28 once per live state before applying the table 30 floor."""
    groups = active if now is None else live_effects(active, now)
    change = modifier(combat, groups, 1, 28) + extra
    if not change:
        return 1.0
    return 1 + max(combat.speed_floor, change) / 10000


def primary_stat(combat, active, index, base):
    """GetAtbFinal: flat equipment and state amounts precede the percentage."""
    value = base + modifier(combat, active, 0, index)
    rate = modifier(combat, active, 1, index)
    if rate:
        from skill_runtime import as_f32
        value = int(value * as_f32(1 + rate / 10000))
    return max(0, value)


def primary_rate_delta(combat, active, index, base):
    """Change to a precomputed table total that already accounts for flat amounts."""
    if not modifier(combat, active, 1, index):
        return 0
    return primary_stat(combat, active, index, base) - base - modifier(combat, active, 0, index)


def player_physical_power(combat, attrs, equipment, active):
    # Cal_PhAP (fight 16) is converted to Cal_PhDmg (fight 14) before
    # direct damage bonuses. Save attribute 14 is unrelated (rage cap).
    strength = primary_stat(combat, active, 0, attrs.get(3, 0) + equipment[0])
    attack = max(0, strength + attrs[1] + modifier(combat, active, 0, 16))
    attack = attack * max(0, 10000 + modifier(combat, active, 1, 16)) // 10000
    damage = attack // 5 + equipment[14] + modifier(combat, active, 0, 14)
    return max(0, damage * (10000 + modifier(combat, active, 1, 14)) // 10000)


def resisted_seconds(duration, strength, resistance, level, draw):
    """Local GetResistFinalTime, integer seconds. Draw only for eligible durations."""
    if duration <= 2:
        return duration
    level_gap = level - strength if strength > 0 else 0
    resist_gap = resistance - strength if strength > 0 else 0
    chance = min(50, resistance) + max(-15, min(15, resist_gap)) + max(-15, min(15, level_gap))
    if draw(100) >= max(0, min(99, chance)):
        return duration
    spread = max(0, min(100, resistance - strength + 50))
    percent = min(80, max(0, min(20, level_gap)) + (draw(spread) if spread else 0))
    return max(2, duration - 1 - (duration - 1) * percent // 100)


def state_duration(combat, group, seconds, active, now, *, level=0, base=(), player_save=None):
    """Use the recipient's resistance at application. Never reroll while syncing a state."""
    if seconds <= 2 or seconds == float("inf") or not hasattr(combat, "resistance_draw"):
        return seconds
    data = combat.manager.table(205).row(group).cells
    category = int(data[4] or 0)
    if not 1 <= category <= 4:
        return seconds
    # Tables 21/22 attributes 17..20 map to fight modifiers 9..12 through table 30.
    if player_save is not None:
        from player_save_codec import read_player_attributes
        attrs = read_player_attributes(player_save)
        level = attrs[1]
        innate, cap = attrs.get(16 + category, 0), 300
    else:
        innate, cap = (base[category - 1] if base else 0), 3000
    live = (g for g, (_, deadline) in active.items() if deadline > now)
    resistance = max(0, min(cap, innate + modifier(combat, live, 0, 8 + category)))
    return resisted_seconds(seconds, int(data[8] or 0), resistance, level, combat.resistance_draw)


def npc_resistances(fight):
    return tuple(int(fight[index] or 0) for index in range(18, 22))


def maximum_health(combat, base, groups, *, body=None):
    change = (modifier(combat, groups, 0, 1) if body is None
              else primary_stat(combat, groups, 1, body) - body)
    flat = modifier(combat, groups, 0, 4) + 10 * change
    return (base + flat) * (10000 + modifier(combat, groups, 1, 4)) // 10000


# DispelState(2, 1) matches the inclusive category interval 1..7.
# Category 9 is a debuff for display but survives this dispel type.
DISPELLABLE_DEBUFFS = range(1, 8)
DISPELLABLE_BUFFS = range(11, 18)


@dataclass(frozen=True)
class StateDispel:
    limit: int
    categories: range | tuple[int, ...] = ()
    groups: frozenset[int] = frozenset()

    @classmethod
    def on_hit(cls, combat, event, *, recipient="2"):
        return cls.read(combat, event, "2", recipient)

    @classmethod
    def read(cls, combat, event, phase, recipient):
        """Compile a 20006 event only for the phase and actor handled by the caller."""
        if event[1:3] != (phase, "20006") or event[4] != recipient:
            raise ValueError("unexpected dispel trigger or recipient")
        manager = combat.manager if event[5] == "1" else None
        return cls.compile(manager, event, combat._value(event[7], 32))

    @classmethod
    def compile(cls, manager, event, limit):
        mode, value = event[5], parse_int(event[6] or "0")
        if limit < 0:
            raise ValueError(f"unresolved dispel limit {event[0]}")
        if mode == "0" and value > 0:
            return cls(limit, groups=frozenset((value,)))
        if mode == "1" and value > 0:
            binding = manager.table(208).row(value).cells[2]
            return cls(limit, groups=frozenset(typed_value(binding, 4)))
        if mode == "2" and value in (0, 1):
            return cls(limit, DISPELLABLE_BUFFS if value == 0 else DISPELLABLE_DEBUFFS)
        if mode == "3" and value >= 0:
            return cls(limit, (value,))
        raise ValueError(f"unsupported dispel {event[0]}")

    def apply(self, combat, active):
        return cleanse_effects(combat, active, self.categories, limit=self.limit, groups=self.groups)


def effect_category(combat, group):
    return int(combat.manager.table(205).row(group).cells[4] or 0)


@dataclass(frozen=True)
class MethodDispels:
    """Self-directed, zero-frame, exit and break rules for one server slot."""
    frames: int
    next_slot: int | None
    enter: tuple
    finish: tuple
    interrupt: tuple
    decision: tuple

    @classmethod
    def compile(cls, combat, definition):
        methods = definition.methods
        result = []
        for slot, method in enumerate(methods):
            phases = {"0": [], "4": [], "5": []}
            for e in method.triggers(20006):
                phase = e[1]
                if e[4] != "0" or phase not in phases or (phase == "0" and parse_int(e[3] or "0")):
                    continue
                phases[phase].append(StateDispel.read(combat, e, phase, "0"))
            successor = slot + 1 if slot + 1 < len(methods) else None
            for e in method.triggers(10006):
                if e[1] == "4" and e[4] == "0":
                    dest = parse_int(e[7] or "0")
                    successor = next((i for i, m in enumerate(methods) if m.key == dest), None)
                    break
            # A state-tested jump must read the state and pay its modified
            # cost before consuming it. The branch picker commits this exit.
            decision = ()
            if any(e[1] == "0" and e[4] == "1" for e in method.triggers(10006)):
                decision = tuple(phases["4"])
                phases["4"].clear()
            result.append(cls(method.frames, successor, tuple(phases["0"]), tuple(phases["4"]),
                              tuple(phases["5"]), decision))
        if not any(m.enter or m.finish or m.interrupt or m.decision for m in result):
            return ()
        if any(m.next_slot is not None and m.next_slot <= i for i, m in enumerate(result)):
            raise ValueError("cyclic natural dispel route requires explicit method jumps")
        return tuple(result)


@dataclass
class DispelCursor:
    """Each cast owns its route. Explicit server jumps replace the natural cursor."""
    methods: tuple[MethodDispels, ...]
    step: float
    slot: int | None = None
    until: float = 0

    def enter(self, combat, active, slot, at):
        self.slot = slot
        method = self.methods[slot]
        self.until = at + method.frames * self.step
        for rule in method.enter:
            rule.apply(combat, active)

    def advance(self, combat, active, at, *, interrupted=False, handoff=False):
        while self.slot is not None:
            method = self.methods[self.slot]
            due = self.until <= at + CONTACT_EPSILON
            if not due and not (interrupted or handoff):
                return
            if not due and interrupted:
                for rule in method.interrupt + method.decision:
                    rule.apply(combat, active)
            for rule in method.finish:
                rule.apply(combat, active)
            self.slot = None
            if not due or method.next_slot is None or ((handoff or interrupted) and self.until + CONTACT_EPSILON >= at):
                return
            self.enter(combat, active, method.next_slot, self.until)


@dataclass(frozen=True)
class MethodState:
    """A hidden 20024 on the caster, paired with a 20006 on this method's exit."""
    group: int
    start: float
    end: float

    @classmethod
    def hidden(cls, combat, method, step):
        exits = {e[6] for e in method.triggers(20006) if e[1] == "4" and e[4:6] == ("0", "0")}
        for e in method.triggers(20024):
            if e[1] != "0" or e[4] != "0" or e[5] not in exits:
                continue
            group = parse_int(e[5])
            if group <= 0 or effect_category(combat, group) != -1:
                continue
            start = parse_int(e[3] or "0") * step
            seconds = parse_int(e[6] or "0")
            end = method.frames * step
            if seconds > 0:
                end = min(end, start + seconds)
            if seconds < 0 or not 0 <= start < end:
                raise ValueError(f"invalid state interval on method {method.key}")
            yield cls(group, start, end)


def defensive_states(combat, player, at):
    """Overlay method-local traits without creating a visible or persistent buff."""
    active = player.timed_buffs
    pending = player.pending_trial_cast
    rules = getattr(combat, "method_states", {})
    if not pending or not pending.started or pending.skill_id not in rules:
        return active
    since = pending.method_since
    slot = pending.packet[8] & 0x7f
    # Only skip empty entry methods. A sibling alternative is never entered
    # by running past the end of a selected method.
    methods = combat.motion_methods[pending.skill_id]
    while slot < len(methods) and methods[slot][0] == 0:
        slot += 1
    for state in rules[pending.skill_id].get(slot, ()):
        if since + state.start <= at + CONTACT_EPSILON < since + state.end:
            if active is player.timed_buffs:
                active = active.copy()
            active[state.group] = (0, since + state.end)
    return active


def state_recovery(maximum, amount, percent):
    if not percent:
        return amount
    from skill_runtime import as_f32
    return int(as_f32(maximum * amount / 100))


def damage_channels(combat, active, now):
    """BeHit trait 4 rejects the impact. Traits 2 and 3 zero separate amounts."""
    physical = spell = True
    for base in live_bases(combat, active, now):
        if int(base[6] or 0):
            return None
        physical &= not int(base[4] or 0)
        spell &= not int(base[5] or 0)
    return physical, spell


def spell_resistance(combat, active, base=0):
    value = base + modifier(combat, active, 0, 29)
    return max(0, value * (10000 + modifier(combat, active, 1, 29)) // 10000)


def breaks_on_hit(combat, group):
    """DirectAddStateGroup indexes table 205 column 20 as deletion cause 4."""
    try:
        row = combat.manager.table(205).row(group).cells
    except KeyError:
        return False
    return len(row) > 20 and int(row[20] or 0) > 0


def _state_children(combat, group, remaining):
    """Resolve positive 205 -> 204 -> 203 references, ignoring empty/excluded slots."""
    try:
        children = combat.manager.table(205).row(group).cells[3]
    except KeyError:
        return
    for token in children.split("*"):
        if not token.strip().isdecimal() or not int(token):
            continue
        try:
            child = combat.manager.table(204).row(int(token)).cells
            # DirectAddStateGroup uses the group timer for 0/-3. Positive
            # child timers can expire earlier within a fixed-duration group.
            seconds = int(child[2] or 0)
            effect = getattr(combat, "effects_by_group", {}).get(group)
            if effect and 0 < seconds < effect.duration and remaining <= effect.duration - seconds:
                continue
            base = int(child[3] or 0)
            if base > 0:
                yield child, combat.manager.table(203).row(base).cells
        except KeyError:
            continue


def state_bases(combat, group, remaining):
    for _, base in _state_children(combat, group, remaining):
        yield base


def trait_values(combat, active, now, column):
    for group, (_, until) in active.items():
        if until > now:
            for child, base in _state_children(combat, group, until - now):
                if column < len(base) and base[column] not in ("", "0"):
                    yield int(child[4] or base[column])


@dataclass(slots=True)
class FearWalk:
    entry: tuple
    steps: int

    @classmethod
    def current(cls, combat, active, now, previous):
        for group, entry in reversed(active.items()):
            if entry[1] <= now:
                continue
            for child, base in _state_children(combat, group, entry[1] - now):
                if len(base) > 24 and int(base[24] or 0) > 0:
                    if previous and previous.entry is entry:
                        return previous
                    steps = int(child[4] or 0) or int(base[24])
                    if steps > 0:
                        return cls(entry, steps)
        return None

    def destination(self, combat, origin, yaw):
        # CServerCha::Logic starts one AngleMove when idle. The value of
        # trait 22 is a divisor, incremented after every attempt.
        initial = float(combat.manager.table(23).row(35).cells[1])
        distance = max(1., initial / self.steps)
        self.steps += 1
        theta = math.radians(yaw - 270)
        x, y, z = origin
        return x + distance * math.cos(theta), y, z - distance * math.sin(theta)


@dataclass(slots=True)
class ShieldBalance:
    """One pending damage transaction. Commit only after reserving all hit packets."""
    remaining: int
    absorbed: list[int] = field(default_factory=list, init=False)
    broken: bool = field(default=False, init=False)
    # None means no positive hit entered DealDamage. Full absorption is 0.
    primary_damage: int | None = field(default=None, init=False)

    def absorb_primary(self, damage):
        self.primary_damage = self.absorb(damage)
        return self.primary_damage

    def absorb(self, damage):
        if damage <= 0 or self.remaining <= 0:
            return damage
        # AbsorbDamage queues deletion only on a strictly positive overflow.
        taken = min(damage, self.remaining)
        self.absorbed.append(taken)
        self.remaining -= taken
        self.broken = damage > taken
        return damage - taken


def extra_hits(combat, active, at, damage, shield=None):
    """DealDamage applies each positive trait 20 after the ordinary shield pass."""
    if damage <= 0 or not active:
        return ()
    result = []
    for value in trait_values(combat, active, at, 22):
        if value <= 0:
            continue
        if shield:
            value = shield.absorb(value)
        if value:
            result.append(value)
    return tuple(result)


def live_bases(combat, active, now):
    for group, (_, until) in active.items():
        if until > now:
            yield from state_bases(combat, group, until - now)


def blocks_motion(combat, active, now):
    # CCha::IsMayMove, traits 6 and 7.
    return any(int(base[8] or 0) or int(base[9] or 0) for base in live_bases(combat, active, now))


def blocks_cast(combat, active, now, exceptions=()):
    # TestUseSkill, traits 5 and 7. One matching group/binding suffices.
    if not any(int(base[7] or 0) or int(base[9] or 0) for base in live_bases(combat, active, now)):
        return False
    return not any(g in exceptions and end > now for g, (_, end) in active.items())


def cast_state_groups(manager, references):
    """Both exceptions and exclusions accept group IDs or table 208 bindings."""
    result = set()
    for ref in typed_value(references, 4) if references else ():
        if ref > 100000:
            try:
                binding = manager.table(208).row(ref - 100000).cells[2]
            except KeyError:
                continue
            result.update(typed_value(binding, 4) if binding else ())
        elif ref > 0:
            result.add(ref)
    return frozenset(result)


def trait_rejection(combat, active, key, now, save=None):
    if not active:
        return 0
    flags = getattr(combat, "skill_traits", {}).get(key, 0)
    if flags and any(0 < bit < 31 and flags & (1 << bit) for bit in trait_values(combat, active, now, 36)):
        return 0xDD
    physical = spell = False
    for base in live_bases(combat, active, now):
        physical |= bool(int(base[2] or 0))
        spell |= bool(int(base[3] or 0))
    if physical or spell:
        return combat.attack_rejection(key, physical, spell, save)
    return 0


def trait_excludes_skill(combat, active, key, now):
    return bool(trait_rejection(combat, active, key, now))


def skill_rejection(combat, active, key, now, save=None):
    reason = trait_rejection(combat, active, key, now, save)
    if reason:
        return reason
    forbidden = getattr(combat, "cast_forbidden", {}).get(key, ())
    return 0xDD if any(group in active and active[group][1] > now for group in forbidden) else 0


def excludes_skill(combat, active, key, now):
    return bool(skill_rejection(combat, active, key, now))


def resists_posture(combat, active, now):
    """SetStatus queries trait 29, independently of harmful state categories."""
    return any(int(base[31] or 0) for base in live_bases(combat, active, now))


def resists_effect(combat, active, group, now):
    if not active:
        return False
    category = effect_category(combat, group)
    for source, (_, end) in active.items():
        if end <= now:
            continue
        for child, base in _state_children(combat, source, end - now):
            # State data column 4 overrides each non-zero trait of its base.
            # AddStateGroup checks every entry. Trait 15 accepts a specific
            # exclusion, -1 for the source itself, or a binding allowlist.
            param = int(child[4] or 0)
            if int(base[29] or 0) and (param or int(base[29])) in (-10, category):
                return True
            if end > now + CONTACT_EPSILON and int(base[17] or 0):
                value = param or int(base[17])
                if value > 100000:
                    if group not in cast_state_groups(combat.manager, str(value)):
                        return True
                elif value == group or (value == -1 and group == source):
                    return True
    effects = getattr(combat, "effects_by_group", {})
    return any(category in effects[key].immune_categories for key, (_, end) in active.items()
               if end > now and key in effects)


def cleanse_effects(combat, active, categories=DISPELLABLE_DEBUFFS, *, limit=None, groups=()):
    # The server walks its multimap keyed by group ID, not acquisition order.
    limit = limit if limit and limit > 0 else 100
    removed = 0
    for group in sorted(active):
        if group in groups or (categories and effect_category(combat, group) in categories):
            del active[group]
            removed += 1
            if removed == limit:
                break
    return removed


def replace_effect(combat, active, effect):
    for g in tuple(active):
        other = combat.effects_by_group.get(g)
        if other and other.family == effect.family:
            del active[g]
