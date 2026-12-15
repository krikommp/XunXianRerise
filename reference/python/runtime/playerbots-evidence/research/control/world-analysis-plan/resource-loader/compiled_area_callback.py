"""Compile an original double-integer fixture in an isolated Python process."""

import hashlib
import inspect
from types import FunctionType

from compiled_callback import _compile_fixture
from startup_script_dispatch import dispatch_callback


_SOURCE = b"""def capture_region(scene_instance, region):
    received.append((scene_instance, region))

def wrong_arity(scene_instance):
    received.append((scene_instance,))
"""
_SYNTAX_ERROR = b"def capture_region(scene_instance, region:\n    pass\n"
CASES = ("enabled", "syntax_error", "arity_mismatch", "prepare_rejected")


class _CompiledContext:
    def __init__(self, function, prepare_result):
        self.function = function
        self.prepare_result = prepare_result
        self.calls = []
        self.values = []

    def prepare(self, function_id):
        self.calls.append({"stage": "prepare", "function_id": function_id, "return": self.prepare_result})
        return self.prepare_result

    def set_dword(self, index, value):
        self.values.append(value)
        self.calls.append({"stage": "set_argument", "index": index, "value": value, "return": 0})
        return 0

    def execute(self, mode):
        self.function(*self.values)
        self.calls.append({"stage": "execute", "mode": mode, "return": 0})
        return 0


def run_compiled_area_callback(case, arguments):
    if case not in CASES:
        raise ValueError("unknown compiled area callback fixture")
    if len(arguments) != 2 or any(type(value) is not int or not -(2**31) <= value < 2**31 for value in arguments):
        raise ValueError("the area callback fixture requires two signed 32-bit integers")
    source = _SYNTAX_ERROR if case == "syntax_error" else _SOURCE
    received = []
    compilation, namespace = _compile_fixture(source, "<original-area-callback-fixture>", {"received": received})
    symbol = "wrong_arity" if case == "arity_mismatch" else "capture_region"
    function = namespace.get(symbol) if namespace is not None else None
    arity = len(inspect.signature(function).parameters) if isinstance(function, FunctionType) else None
    slot = 0 if arity == 2 else -1
    if namespace is None:
        lookup = "skipped_compile_failed"
    elif arity is None:
        lookup = "missing_declaration"
    else:
        lookup = "found" if slot == 0 else "arity_mismatch"
    context = _CompiledContext(function, -2 if case == "prepare_rejected" else 0)
    wrapped = dispatch_callback(slot, context, arguments)
    return {"source_sha256": hashlib.sha256(source).hexdigest(), "compilation": compilation,
            "lookup": {"symbol": symbol, "arity": arity, "status": lookup},
            "slot_read": slot, "engine_calls": context.calls, "wrapper_return": wrapped,
            "received_arguments": received, "body_entered": bool(received)}
