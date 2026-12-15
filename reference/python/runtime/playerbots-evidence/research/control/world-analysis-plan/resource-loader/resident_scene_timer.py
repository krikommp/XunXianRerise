"""Run archived resource, state-write, and entry-guard observations on the resident clock."""

from resident_world_clock import LOGIC_STEP_MS
from scene_player_entry_fixture import scene_player_entry_input
from scene_timer_state_fixture import scene_timer_state_input
from startup_scene_timer import _TimerQueue, scene_timer_input
from table_loader import AmbiguousRow, MissingRow


class SceneTempState:
    def __init__(self):
        self.words: list[int] | None = None

    def word(self, slot):
        if not 0 <= slot < 100:
            return None
        return self.words[slot] if self.words is not None else 0

    def read_word(self, slot):
        if not 0 <= slot < 100:
            return None
        if self.words is None:
            self.words = [0] * 100
        return self.words[slot]

    def set_word(self, slot, value):
        if not 0 <= slot < 100:
            return False
        if self.words is None:
            self.words = [0] * 100
        value &= (1 << 32) - 1
        if self.words[slot] == value:
            return False
        self.words[slot] = value
        return True


class ResidentSceneTimer:
    def __init__(self, snapshot, by_instance, *, temp_states=None, lifecycle=None):
        self.snapshot = snapshot
        self.source = scene_timer_input(snapshot.configured_preload, snapshot.data.scripts)
        self.callback_source = scene_timer_state_input(self.source, snapshot.data.scripts)
        main = getattr(snapshot.data, "main", None)
        sources = getattr(snapshot.data, "script_sources", None)
        self.entry_source = (
            scene_player_entry_input(main, snapshot.data.scripts, sources, self.callback_source)
            if main is not None and sources is not None
            else {"state": "script_inputs_unavailable"}
        )
        self.by_instance = by_instance
        self.temp_states = temp_states if temp_states is not None else {}
        self.lifecycle = lifecycle
        matches = [instance_id for instance_id, (entry, _) in by_instance.items() if entry["scene_id"] == 71]
        self.target = matches[0] if len(matches) == 1 and self.source["state"] == "resolved" else None
        self.queue = _TimerQueue(LOGIC_STEP_MS)
        self.submission = None
        self.observation = None
        self.calls = 0
        self.outcome = None
        self.entry_submissions = []
        self.entry_observations = []

    def schedule_player_entry(self, sample_ms, instance_id, player_identity):
        if self.entry_source["state"] != "resolved":
            raise ValueError(f"entry guard source is not resolved: {self.entry_source['state']}")
        if instance_id != self.target:
            raise LookupError(f"entry guard target is not resident instance {instance_id}")
        submission = self.queue.add(
            sample_ms, self.entry_source["delay_steps"], "resident_resources", "observe_player_entry",
            (instance_id, player_identity), queue_accepts=True,
        )
        self.entry_submissions.append({"instance_id": instance_id, "player_identity": player_identity, **submission})
        return self.entry_submissions[-1]

    def _evaluate_player_entry(self, instance_id, player_identity, sample):
        target = self.by_instance.get(instance_id)
        if target is None:
            self.entry_observations.append({"state": "scene_unavailable", "instance_id": instance_id,
                                            "player_identity": player_identity, "evaluated_tick_ms": sample})
            return
        actor = None
        if self.lifecycle is not None:
            for identity, _, candidate in self.lifecycle.generation_records():
                if identity == player_identity:
                    actor = candidate
                    break
        if actor is None or actor.placement is None:
            self.entry_observations.append({"state": "player_unavailable", "instance_id": instance_id,
                                            "player_identity": player_identity, "evaluated_tick_ms": sample})
            return
        table = self.snapshot.data.main.manager.tables.get(self.entry_source["definition"]["table_id"])
        try:
            if table is None:
                raise MissingRow("table unavailable")
            table.row(self.entry_source["definition"]["row_key"])
        except (AmbiguousRow, MissingRow):
            self.entry_observations.append({"state": "definition_missing", "instance_id": instance_id,
                                            "player_identity": player_identity, "evaluated_tick_ms": sample})
            return
        state = self.temp_states.get(instance_id)
        if state is None:
            self.entry_observations.append({"state": "scene_temp_state_unavailable", "instance_id": instance_id,
                                            "player_identity": player_identity, "evaluated_tick_ms": sample})
            return
        slot = self.callback_source["constants"]["slot"]["value"]
        expected = self.callback_source["constants"]["value"]["value"]
        flag = state.read_word(slot)
        self.entry_observations.append({
            "state": "guards_passed" if flag == expected else "flag_not_enabled",
            "instance_id": instance_id,
            "scene_id": target[1].entry.scene_id,
            "player_identity": player_identity,
            "player_scene_id": actor.placement.scene.scene_id,
            "flag_read": flag,
            "expected_value": expected,
            "evaluated_tick_ms": sample,
        })

    def observe(self, sample, clock_result, *, first_sample=None):
        if self.target is None or clock_result["state"] == "stopped":
            return []
        if self.submission is None:
            start = sample if first_sample is None else first_sample
            self.submission = self.queue.add(start, self.source["delay_steps"], "resident_resources", "observe_scene",
                                             (self.target,), queue_accepts=True)

        def record(instance_id):
            target = self.by_instance.get(instance_id)
            if target is None:
                self.outcome = "instance_unavailable"
                return
            _, scene = target
            self.calls += 1
            self.outcome = "observed"
            areas = scene.business_areas
            observation = {"instance_id": instance_id, "scene_id": scene.entry.scene_id,
                           "observed_tick_ms": sample, "directory": scene.entry.directory,
                           "effective_area_ids": list(areas.effective_ids) if areas is not None else None}
            if self.callback_source["state"] == "resolved" and instance_id in self.temp_states:
                slot = self.callback_source["constants"]["slot"]["value"]
                value = self.callback_source["constants"]["value"]["value"]
                state = self.temp_states[instance_id]
                before = state.word(slot)
                allocated_before = state.words is not None
                changed = state.set_word(slot, value)
                observation["state_write"] = {
                    "slot": slot, "value": value, "before": before, "after": state.word(slot),
                    "setter_return": changed, "allocated_before": allocated_before,
                    "allocated_after": state.words is not None,
                }
            self.observation = observation

        def record_entry(instance_id, player_identity):
            self._evaluate_player_entry(instance_id, player_identity, sample)

        def resolve(_module, declaration):
            if declaration == "observe_scene":
                return "called", record
            if declaration == "observe_player_entry":
                return "called", record_entry
            return "missing_declaration", None

        events = []
        for _ in range(clock_result["world_steps"]):
            events.extend(self.queue.poll(sample, resolve))
        return events

    def observation_for(self, instance_id):
        if self.observation is not None and self.observation["instance_id"] == instance_id:
            return self.observation
        return None

    def summary(self):
        return {"scope": "offline_resident_resource_observation", "source": self.source,
                "callback_source": self.callback_source, "entry_source": self.entry_source,
                "instance_id": self.target,
                "state": ("fired" if self.outcome else "queued" if self.submission else
                          "waiting_for_clock" if self.target is not None else "scene_unavailable"),
                "submission": self.submission, "pending_timers": len(self.queue.pending),
                "dispatch_outcome": self.outcome, "observation_count": self.calls, "observation": self.observation,
                "entry_observations": list(self.entry_observations)}
