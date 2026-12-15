"""Advance an offline resource session from explicitly supplied clock samples."""

from dataclasses import dataclass


_TICK_MASK = (1 << 32) - 1
_TICK_HALF = 1 << 31
LOGIC_STEP_MS = 40


@dataclass
class ResidentWorldClock:
    logical_tick: int | None = None
    logic_entries: int = 0
    world_steps: int = 0

    def advance(self, now, *, stopped=False, paused=False, first_sample=None, cap_sample=None):
        samples = {"tick_ms": now, "first_sample_ms": first_sample, "cap_sample_ms": cap_sample}
        for name, sample in samples.items():
            if sample is None and name != "tick_ms":
                continue
            if type(sample) is not int or not 0 <= sample <= _TICK_MASK:
                raise ValueError(f"{name} must be an unsigned 32-bit integer")
        if stopped:
            return self.result("stopped")
        initial = self.logical_tick is None
        if initial:
            self.logical_tick = now if first_sample is None else first_sample

        elapsed = ((now - self.logical_tick + _TICK_HALF) & _TICK_MASK) - _TICK_HALF
        resynchronized = elapsed > 1000
        # The first comparison retains the old delta. Subsequent steps see the reset base.
        if resynchronized:
            self.logical_tick = now
        steps = 1 if resynchronized else min(max(0, elapsed // LOGIC_STEP_MS), 11)
        if not steps:
            return self.result("clock_initialized" if initial else "waiting")
        self.logic_entries += steps
        performed = 0 if paused else steps
        self.world_steps += performed
        capped = steps == 11
        if capped:
            self.logical_tick = now if cap_sample is None else cap_sample
        else:
            self.logical_tick = (self.logical_tick + steps * LOGIC_STEP_MS) & _TICK_MASK
        state = "clock_resynchronized" if resynchronized else "catchup_capped" if capped else "advanced"
        return self.result(state, entries=steps, performed=performed)

    def result(self, state, *, entries=0, performed=0):
        return {"scope": "offline_resident_clock", "state": state, "step_ms": LOGIC_STEP_MS,
                "logical_tick_ms": self.logical_tick, "logic_entries": entries, "world_steps": performed,
                "total_logic_entries": self.logic_entries, "total_world_steps": self.world_steps}
