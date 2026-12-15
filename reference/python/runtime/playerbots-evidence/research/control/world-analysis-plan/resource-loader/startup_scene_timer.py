"""Read scene 71's timer request and replay it with an explicit fixture clock."""

import math
import re
from dataclasses import dataclass

from source_lex import mask_comments
from startup_script_dispatch import CASES, _replay


_INITIAL_TICK_MS = 1000
_LOGIC_STEP_MS = 40
_TICK_MASK = (1 << 32) - 1
_CALL = re.compile(
    r'\s*void\s+Scn_Init\(\s*int\s+(?P<instance>\w+)\s*,\s*int\s+\w+\s*\)\s*\{\s*'
    r'(?P<call>G_AddTimerFunc1)\s*\(\s*NULL\s*,\s*"(?P<function>[A-Za-z_]\w*)"\s*,\s*'
    r'(?P<delay>[0-9]+(?:[ \t]*\*[ \t]*[0-9]+)*)\s*,\s*(?P=instance)\s*\)\s*;\s*\}'
)


def scene_timer_input(report, scripts):
    projection = report.get("script_requests")
    if projection is None or projection["state"] != "collected":
        return {"state": "script_requests_unavailable"}
    targets = [scene["scene_request"] for scene in projection["scenes"] if scene["scene_id"] == 71
               and scene["scene_request"].get("connection_key") == "c_washi"
               and scene["scene_request"]["state"] == "static_candidate"]
    if len(targets) != 1:
        return {"state": "scene_request_unavailable"}
    request, = targets
    evidence, = request["sources"]
    definition, = evidence["matching_definitions"]
    path = definition["path"]
    lines = mask_comments(scripts[path].text).splitlines(keepends=True)
    index = definition["line"] - 1
    match = _CALL.match("".join(lines[index:]))
    if match is None:
        return {"state": "timer_expression_unverified"}
    delay = match["delay"]
    steps = math.prod(int(token) for token in delay.split("*"))
    if not 0 < steps * _LOGIC_STEP_MS < 2**31:
        return {"state": "delay_outside_verified_range"}
    function = match["function"]
    target_pattern = re.compile(r"^\s*void\s+" + re.escape(function) + r"\s*\(\s*int\s+\w+\s*\)")
    targets = [line for line, text in enumerate(lines, 1) if target_pattern.match(text)]
    if len(targets) != 1:
        return {"state": "timer_function_unverified"}
    call_line = index + match.string.count("\n", 0, match.start("call")) + 1
    return {"state": "resolved", "source_path": path, "source": evidence["resource"],
            "call_line": call_line, "slot": request["slot"], "connection_key": request["connection_key"],
            "target_module": request["connection_key"], "target_module_argument": None,
            "target_function": function, "target_definition_line": targets[0], "target_parameter_count": 1,
            "target_declaration": f"void {function}(int)",
            "delay_expression": delay, "delay_steps": steps, "callback_argument": "scene_auto_id"}


@dataclass(frozen=True)
class _Timer:
    timer_id: int
    due_tick: int
    module: str
    declaration: str
    arguments: tuple[int, ...]


def _tick_difference(due, now):
    return ((due - now + 2**31) & _TICK_MASK) - 2**31


class _TimerQueue:
    def __init__(self, step_ms):
        self.step_ms = step_ms
        self.pending = []
        self.published_ids = set()
        self.next_id = 1

    def add(self, tick, steps, module, declaration, arguments, *, queue_accepts):
        delay = steps * self.step_ms
        if not 0 <= delay < 2**31:
            raise ValueError("fixture delay must fit within half the tick cycle")
        timer = _Timer(self.next_id, (tick + delay) & _TICK_MASK, module, declaration, tuple(arguments))
        self.next_id += 1
        self.published_ids.add(timer.timer_id)
        if queue_accepts:
            self.pending.append(timer)
        return {"returned_timer_id": timer.timer_id, "scheduled": queue_accepts, "due_tick": timer.due_tick}

    def poll(self, tick, resolve):
        events = []
        while self.pending:
            timer = min(self.pending, key=lambda item: _tick_difference(item.due_tick, tick))
            if _tick_difference(timer.due_tick, tick) > 0:
                break
            self.published_ids.remove(timer.timer_id)
            state, callback = resolve(timer.module, timer.declaration)
            if callback is not None:
                callback(*timer.arguments)
            events.append({"timer_id": timer.timer_id, "module": timer.module, "declaration": timer.declaration,
                           "arguments": list(timer.arguments), "state": state, "wrapper_return": callback is not None})
            self.pending.remove(timer)
        return events


def timer_fixture_instance(report, source):
    timers = []

    def collect(events, request, case, auto_id=None):
        if request.get("connection_key") == source["connection_key"] and request["slot"] == source["slot"]:
            timers.append(auto_id)

    _replay(report, report["script_requests"], CASES[0], dispatch=collect)
    return timers[0] if len(timers) == 1 else None


def scene_timer_fixture(report):
    source = report.get("scene_timer_input", {"state": "script_requests_unavailable"})
    result = {"scope": "synthetic_scene_startup_timer", "state": source["state"], "cases": []}
    if source["state"] != "resolved":
        return result
    instance = timer_fixture_instance(report, source)
    if instance is None:
        return {**result, "state": "fixture_instance_unavailable"}
    for name in ("accepted", "enqueue_rejected", "missing_module", "missing_declaration", "tick_wrap"):
        queue = _TimerQueue(_LOGIC_STEP_MS)
        recorded, lookups = [], []
        module, declaration = source["target_module"], source["target_declaration"]
        registry = {} if name == "missing_module" else {module: {}}
        if name not in ("missing_module", "missing_declaration"):
            registry[module][declaration] = recorded.append

        def resolve(target_module, target_decl):
            lookups.append({"module": target_module, "declaration": target_decl,
                            "published_ids": sorted(queue.published_ids)})
            functions = registry.get(target_module)
            if functions is None:
                return "missing_module", None
            callback = functions.get(target_decl)
            return ("called", callback) if callback is not None else ("missing_declaration", None)

        start = 0xfffffff0 if name == "tick_wrap" else _INITIAL_TICK_MS
        submission = queue.add(start, source["delay_steps"], module, declaration, (instance,),
                               queue_accepts=name != "enqueue_rejected")
        due = submission["due_tick"]
        polls = [{"tick": tick, "dispatch": queue.poll(tick, resolve)}
                 for tick in (start, (due - 1) & _TICK_MASK, due, (due + 1) & _TICK_MASK)]
        result["cases"].append({"case": name, "fixture_start_tick": start, "submission": submission, "polls": polls,
                                "lookup_requests": lookups, "received_arguments": recorded})
    return {**result, "state": "replayed", "fixture_logic_step_ms": _LOGIC_STEP_MS,
            "fixture_scene_auto_id": instance}
