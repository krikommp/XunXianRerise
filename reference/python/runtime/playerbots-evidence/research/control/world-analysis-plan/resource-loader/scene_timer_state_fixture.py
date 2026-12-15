"""Project the archived state write and replay it on a synthetic scene index."""

import re
from dataclasses import dataclass

from source_lex import mask_comments
from startup_scene_timer import _INITIAL_TICK_MS, _LOGIC_STEP_MS, _TimerQueue, timer_fixture_instance


_BODY = (
    r"\s*void\s+{function}\s*\(\s*int\s+(?P<instance>\w+)\s*\)\s*\{{"
    r"\s*UtilityData\s+(?P<helper>\w+)\s*;\s*"
    r"if\s*\(\s*!\s*(?P=helper)\.CheckScn\s*\(\s*(?P=instance)\s*\)\s*\)\s*return\s*;"
    r"\s*CScnUnitS\s*\*\s*(?P<scene>\w+)\s*=\s*(?P=helper)\.GetScnUnit\s*\(\s*\)\s*;"
    r"\s*(?P=scene)->(?P<setter>SetDWordTemp)\s*\(\s*(?P<slot>\w+)\s*,\s*(?P<value>\w+)\s*\)\s*;\s*\}}"
)


def scene_timer_state_input(timer, scripts):
    if timer["state"] != "resolved":
        return {"state": timer["state"]}
    path = timer["source_path"]
    lines = mask_comments(scripts[path].text).splitlines(keepends=True)
    start = timer["target_definition_line"] - 1
    match = re.match(_BODY.format(function=re.escape(timer["target_function"])), "".join(lines[start:]))
    if match is None:
        return {"state": "callback_body_unverified"}
    constants = {}
    for field in ("slot", "value"):
        name = match[field]
        pattern = re.compile(r"^\s*#\s*define\s+" + re.escape(name) + r"[ \t]+([0-9]+)\s*$")
        matches = [(line, int(found[1])) for line, text in enumerate(lines, 1)
                   if (found := pattern.fullmatch(text))]
        if len(matches) != 1 or matches[0][1] >= 2**31:
            return {"state": "callback_constant_unverified", "name": name}
        line, value = matches[0]
        constants[field] = {"name": name, "line": line, "value": value}
    return {"state": "resolved", "source_path": path, "definition_line": start + 1, "constants": constants,
            "write_line": start + match.string.count("\n", 0, match.start("setter")) + 1,
            "lookup_key": "scene_auto_id"}


@dataclass
class FixtureScene:
    auto_id: int
    table_id: int
    attached: bool
    has_object_manager: bool = True
    words: list[int] | None = None

    def word(self, slot):
        if not 0 <= slot < 100:
            return None
        return self.words[slot] if self.words is not None else 0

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


def _callback(scene_by_id, auto_id, slot, value):
    scene = scene_by_id.get(auto_id)
    if scene is None:
        return {"state": "scene_missing", "auto_id": auto_id, "setter_return": None}
    if not scene.has_object_manager:
        return {"state": "object_manager_missing", "auto_id": auto_id, "setter_return": None}
    before = scene.word(slot)
    allocated = scene.words is not None
    changed = scene.set_word(slot, value)
    status = "written" if changed else ("slot_out_of_range" if before is None else "unchanged")
    return {"state": status, "auto_id": auto_id, "table_id": scene.table_id, "attached": scene.attached,
            "slot": slot, "before": before, "after": scene.word(slot), "setter_return": changed,
            "allocated_before": allocated, "allocated_after": scene.words is not None}


def scene_timer_state_fixture(report):
    source = report.get("scene_timer_state_input", {"state": "script_requests_unavailable"})
    result = {"scope": "synthetic_scene_timer_state", "state": source["state"], "cases": []}
    if source["state"] != "resolved":
        return result
    timer = report["scene_timer_input"]
    instance = timer_fixture_instance(report, timer)
    if instance is None:
        return {**result, "state": "fixture_instance_unavailable"}
    slot, value = (source["constants"][key]["value"] for key in ("slot", "value"))
    for name in ("attached_original", "indexed_before_attachment", "indexed_without_object_manager", "already_equal",
                 "removed", "replacement_new_id", "same_auto_id"):
        original = FixtureScene(instance, 71, False)
        scene_by_id = {instance: original}
        replacement = None
        queue = _TimerQueue(_LOGIC_STEP_MS)
        submission = queue.add(_INITIAL_TICK_MS, timer["delay_steps"], timer["target_module"],
                               timer["target_declaration"], (instance,), queue_accepts=True)
        if name != "indexed_before_attachment":
            original.attached = True
        if name == "indexed_without_object_manager":
            original.has_object_manager = False
        if name == "already_equal":
            original.set_word(slot, value)
        if name in ("removed", "replacement_new_id", "same_auto_id"):
            original.attached = False
            del scene_by_id[instance]
        if name in ("replacement_new_id", "same_auto_id"):
            replacement_id = instance if name == "same_auto_id" else instance + 1000
            replacement = FixtureScene(replacement_id, 80, False)
            scene_by_id[replacement_id] = replacement

        callbacks = []

        def resolve(module, declaration):
            def callback(auto_id):
                callbacks.append(_callback(scene_by_id, auto_id, slot, value))

            return "called", callback

        before_due = queue.poll(submission["due_tick"] - 1, resolve)
        dispatch = queue.poll(submission["due_tick"], resolve)
        after_due = queue.poll(submission["due_tick"] + 1, resolve)
        result["cases"].append({"case": name, "submission": submission, "before_due": before_due,
                                "dispatch": dispatch, "after_due": after_due, "callback": callbacks,
                                "original_word": original.word(slot),
                                "replacement_word": replacement.word(slot) if replacement is not None else None})
    return {**result, "state": "replayed", "fixture_scene_auto_id": instance}
