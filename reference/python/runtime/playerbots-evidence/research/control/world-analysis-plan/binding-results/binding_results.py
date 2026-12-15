"""Consume table 149 callback binding evidence without calling the engine."""

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

ENGINE_SHA256 = "9a19e9c8deaefeb8ba35d61f10ccc6f32d166ef2ee2aedf1f3ecf06cfa7109bb"
INITIAL_SLOT_VALUE = -1
FIRST_SLOT_COLUMN = 3
_SHA256 = re.compile(r"[0-9a-f]{64}")
_DECIMAL = re.compile(r"[ \t\r\n\v\f]*([+-]?[0-9]+)")


def _int32(value):
    return type(value) is int and -(2**31) <= value < 2**31


def _integer_cell(raw):
    """Read the table's string-backed integer fields using the native decimal prefix."""
    match = _DECIMAL.match(raw or "")
    if match is None:
        return 0
    digits = match[1].lstrip("+-").lstrip("0")
    if len(digits) > 10:
        return None
    value = int(("-" if match[1].startswith("-") else "") + (digits or "0"))
    return value if _int32(value) else None


def _key(text):
    if not isinstance(text, str) or not text.isascii() or "\0" in text:
        raise ValueError("connection keys must be ASCII text without NUL")
    return text.lower()


def _source_identity(sources):
    return tuple((member["path"], member["sha256"]) for member in sources)


@dataclass(frozen=True)
class Observation:
    result: str
    value: int | bool | None
    declaration: str | None
    origin: str


class BindingEvidence:
    """One capture or fixture. The artifact is checksum-checked at load time."""

    def __init__(self, path, *, expected_sha256):
        data = Path(path).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != expected_sha256:
            raise ValueError("binding evidence SHA-256 mismatch")
        document = json.loads(data)
        if not isinstance(document, dict) or document.get("schema") != "table149-binding-v1":
            raise ValueError("unsupported binding evidence schema")
        self.kind = document.get("kind")
        if self.kind not in ("native_capture", "log_insufficient", "simulation"):
            raise ValueError("invalid binding evidence kind")
        self.capture_id = document.get("capture_id")
        self.origin = document.get("origin")
        if not all(isinstance(item, str) and item.strip() for item in (self.capture_id, self.origin)):
            raise ValueError("binding evidence requires a capture ID and origin")
        self.sha256 = digest
        members = document.get("table_members")
        if not isinstance(members, list) or not members or not all(
            isinstance(member, dict) and isinstance(member.get("path"), str)
            and isinstance(member.get("sha256"), str) and _SHA256.fullmatch(member["sha256"])
            for member in members
        ):
            raise ValueError("binding evidence requires table member paths and SHA-256")
        self.table_members = _source_identity(members)
        self.engine_sha256 = document.get("engine_sha256")
        if self.kind == "native_capture" and self.engine_sha256 != ENGINE_SHA256:
            raise ValueError("native capture requires the confirmed engine SHA-256")
        if self.kind != "native_capture" and self.engine_sha256 is not None:
            raise ValueError("only native captures carry an engine SHA-256")
        records = document.get("records")
        if not isinstance(records, list) or (self.kind == "log_insufficient" and records):
            raise ValueError("incomplete logs may carry provenance but no result records")
        observations = {}
        for record in records:
            if not isinstance(record, dict):
                raise ValueError("binding result record must be an object")
            path, line, key, slot = (record.get(field) for field in ("path", "line", "script_key", "slot"))
            result, value = record.get("result"), record.get("value")
            declaration = record.get("declaration")
            origin = record.get("origin", self.origin)
            if not isinstance(path, str) or not path or type(line) is not int or line < 1:
                raise ValueError("binding result requires a table path and one-based line")
            if not isinstance(origin, str) or not origin.strip():
                raise ValueError("binding result origin must be nonempty text")
            _key(key)
            if result == "module_missing":
                valid = slot is None and value is None and declaration is None
            elif type(slot) is not int or slot < 0:
                valid = False
            elif result == "lookup_return":
                valid = _int32(value) and isinstance(declaration, str)
            elif result == "slot_read":
                valid = _int32(value) and declaration is None
            elif result == "slot_available":
                valid = type(value) is bool and declaration is None
            else:
                valid = False
            if not valid:
                raise ValueError(f"invalid binding result record at {path}:{line}, slot {slot!r}")
            phase = {"module_missing": "module", "lookup_return": "lookup"}.get(result, "slot")
            address = (path, line, key, slot, phase)
            if address in observations:
                raise ValueError(f"duplicate {phase} binding result at {path}:{line}, slot {slot!r}")
            observations[address] = Observation(result, value, declaration, origin)
        self.observations = MappingProxyType(observations)

    def provenance(self):
        return {"kind": self.kind, "capture_id": self.capture_id, "origin": self.origin,
                "sha256": self.sha256, "engine_sha256": self.engine_sha256,
                "table_members": self.table_members}


class BindingResults:
    """Read a resident ScriptRegistration with optional evidence from one binding run."""

    def __init__(self, registration, evidence=None):
        self.registration = registration
        self.evidence = evidence
        self._rows = {}
        for row in registration.rows:
            if isinstance(row.script_key, str) and row.script_key.isascii() and "\0" not in row.script_key:
                self._rows.setdefault(_key(row.script_key), []).append(row)
        if evidence is not None:
            self._validate(evidence)

    def _validate(self, evidence):
        if evidence.table_members != _source_identity(self.registration.sources):
            raise ValueError("binding evidence does not match the loaded table 149")
        by_address = {(row.path, row.line, row.script_key): row for row in self.registration.rows}
        for (path, line, key, slot, phase), observation in evidence.observations.items():
            row = by_address.get((path, line, key))
            if row is None:
                raise ValueError(f"binding evidence row mismatch at {path}:{line}")
            if slot is None:
                continue
            column = slot + FIRST_SLOT_COLUMN
            if slot >= len(self.registration.slots) or column >= len(row.raw_fields):
                raise ValueError(f"binding evidence refers to an absent slot at {path}:{line}")
            enabled = _integer_cell(row.raw_fields[column])
            missing = (path, line, key, None, "module") in evidence.observations
            if phase == "lookup":
                declaration = self.registration.slots[slot].declaration or ""
                if missing or enabled != 1 or declaration != observation.declaration:
                    raise ValueError(f"binding lookup contradicts the request at {path}:{line}, slot {slot}")
            elif missing or (enabled is not None and enabled != 1):
                expected = False if observation.result == "slot_available" else INITIAL_SLOT_VALUE
                if observation.value != expected:
                    raise ValueError(f"binding read contradicts initialization at {path}:{line}, slot {slot}")

    def _row_result(self, row, slot):
        evidence = self.evidence
        address = (row.path, row.line, row.script_key)
        observations = evidence.observations if evidence else {}
        lookup = observations.get((*address, slot.slot, "lookup"))
        observed = observations.get((*address, slot.slot, "slot"))
        missing = observations.get((*address, None, "module"))
        slot_present = slot.column < len(row.raw_fields)
        raw = row.raw_fields[slot.column] if slot_present else None
        flag = _integer_cell(raw) if slot_present else None
        slot_value = available = None
        if observed:
            if observed.result == "slot_read":
                slot_value = observed.value
                available = slot_value >= 0
            else:
                available = observed.value

        if not slot_present:
            state = "slot_absent"
        elif missing:
            state = "module_missing"
        elif observed:
            state = "available" if available else "unavailable"
        elif lookup:
            state = "lookup_error" if lookup.value < 0 else "awaiting_slot_observation"
        elif flag is None:
            state = "flag_conversion_unverified"
        elif flag != 1:
            state = "disabled"
        elif not slot.declaration:
            state = "declaration_missing"
        else:
            state = "awaiting_module_and_declaration_result"

        value_source = evidence.kind if observed else None
        engine_id = slot_value if value_source == "native_capture" and available else None
        return {"path": row.path, "line": row.line, "row_key": row.row_key, "script_key": row.script_key,
                "source_paths": self.registration.paths.get(row.script_key, ()), "flag_raw": raw,
                "flag_value": flag, "requests_lookup_if_module_present": flag == 1,
                "row_slot_count": max(0, len(row.raw_fields) - FIRST_SLOT_COLUMN),
                "state": state, "initial_slot_value": INITIAL_SLOT_VALUE if slot_present else None,
                "lookup_return": lookup.value if lookup else None,
                "lookup_source": evidence.kind if lookup else None,
                "lookup_origin": lookup.origin if lookup else None,
                "slot_value": slot_value, "available": available, "value_source": value_source,
                "slot_origin": observed.origin if observed else None,
                "observation": observed.result if observed else None,
                "module_missing_origin": missing.origin if missing else None,
                "engine_id": engine_id}

    def query(self, script_key, slot):
        folded = _key(script_key)
        metadata = self.registration.slot(slot)
        rows = [self._row_result(row, metadata) for row in self._rows.get(folded, ())]
        selected = rows[0] if rows else None
        return {"script_key": script_key, "slot": slot, "column": metadata.column,
                "declaration": metadata.declaration,
                "player_argument_raw": metadata.player_argument_raw,
                "player_argument_position": _integer_cell(metadata.player_argument_raw),
                "table_sources": [dict(source) for source in self.registration.sources],
                "selection": "first_registration" if selected else "script_key_absent",
                "selected": selected, "registrations": rows,
                "available": selected["available"] if selected else None,
                "native_exists": selected["available"] if selected and selected["value_source"] == "native_capture" else None,
                "evidence": self.evidence.provenance() if self.evidence else None}
