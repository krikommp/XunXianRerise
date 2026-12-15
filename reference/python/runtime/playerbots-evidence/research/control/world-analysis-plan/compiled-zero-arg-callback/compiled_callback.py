"""Compile and execute only the fixed original fixture in isolated Python workers."""

import argparse
import hashlib
import inspect
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import FunctionType

_VALID_SOURCE = b"""def pulse():
    counter["calls"] += 1

def wrong_arity(value):
    counter["calls"] += value
"""
_INVALID_SOURCE = b"""def pulse(
    counter["calls"] += 1
"""
_SLOT = 0
_LOCAL_FUNCTION_ID = 0


@dataclass(frozen=True)
class Case:
    valid_source: bool = True
    symbol: str = "pulse"
    enabled: bool = True
    observe_slot: bool = True


_CASES = {
    "enabled": Case(),
    "syntax_error": Case(valid_source=False),
    "missing_declaration": Case(symbol="absent"),
    "arity_mismatch": Case(symbol="wrong_arity"),
    "disabled": Case(enabled=False),
    "lookup_only": Case(observe_slot=False),
}
FIXTURE_CASES = tuple(_CASES)


def _lookup(namespace, case):
    if namespace is None:
        return {"status": "skipped_compile_failed", "local_function_id": None}, None
    if not case.enabled:
        return {"status": "skipped_disabled", "local_function_id": None}, None
    candidate = namespace.get(case.symbol)
    if not isinstance(candidate, FunctionType):
        return {"status": "missing_declaration", "local_function_id": None}, None
    arity = len(inspect.signature(candidate).parameters)
    if arity != 0:
        return {"status": "arity_mismatch", "arity": arity, "local_function_id": None}, None
    return {"status": "found", "arity": arity, "local_function_id": _LOCAL_FUNCTION_ID}, candidate


def _require_isolation():
    if not (sys.flags.isolated and sys.flags.no_site):
        raise RuntimeError("worker requires isolated Python with site disabled")


def _compile_fixture(source, filename, globals_):
    _require_isolation()
    try:
        code = compile(source, filename, "exec", dont_inherit=True)
    except SyntaxError as error:
        return {"status": "syntax_error", "error_type": type(error).__name__, "line": error.lineno}, None
    namespace = {**globals_, "__builtins__": {}}
    exec(code, namespace)
    return {"status": "compiled", "code_name": code.co_name}, namespace


def run_fixture(name: str) -> dict:
    """Run a preset fixture in an already isolated Python interpreter."""
    _require_isolation()
    if type(name) is not str or name not in FIXTURE_CASES:
        raise ValueError("unknown fixed callback fixture")
    case = _CASES[name]
    source = _VALID_SOURCE if case.valid_source else _INVALID_SOURCE
    counter = {"calls": 0}
    compilation, namespace = _compile_fixture(source, "<original-callback-fixture>", {"counter": counter})

    lookup, function = _lookup(namespace, case)
    slot_bank = {_SLOT: -1}
    callbacks = {}
    if function is not None:
        handle = lookup["local_function_id"]
        callbacks[handle] = function
        slot_bank[_SLOT] = handle

    slot_value = slot_bank[_SLOT] if case.observe_slot else None
    before = counter["calls"]
    selected = callbacks.get(slot_value)
    if selected is not None:
        selected()
    after = counter["calls"]
    return {
        "scope": "local_python_compiler_fixture",
        "case": name,
        "worker": {"pid": os.getpid(), "implementation": sys.implementation.name,
                   "version": sys.version.split()[0], "isolated": bool(sys.flags.isolated),
                   "no_site": bool(sys.flags.no_site)},
        "input": {"source_sha256": hashlib.sha256(source).hexdigest(),
                  "declaration": f"{case.symbol}()", "slot": _SLOT, "enabled": case.enabled},
        "compilation": {"api": "builtins.compile", **compilation},
        "module_initialized": namespace is not None,
        "lookup": {"api": "Python namespace and inspect.signature", **lookup},
        "slot_read": {"scope": "fixture_memory", "observed": case.observe_slot, "value": slot_value,
                      "available": None if slot_value is None else slot_value in callbacks},
        "callback": {"source": "compiled_fixture_function", "before": before, "after": after,
                     "call_count": after - before},
    }


def run_all():
    script = Path(__file__).resolve()
    with tempfile.TemporaryDirectory(prefix="compiled-zero-arg-") as scratch:
        return {
            name: json.loads(subprocess.run(
                [sys.executable, "-I", "-S", "-B", str(script), "--worker", name],
                cwd=scratch, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                timeout=15, check=True,
            ).stdout)
            for name in FIXTURE_CASES
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", choices=FIXTURE_CASES, help=argparse.SUPPRESS)
    args = parser.parse_args()
    print(json.dumps(run_all() if args.worker is None else run_fixture(args.worker), indent=2))
