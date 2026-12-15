"""Read table 149 callback registrations and locate matching script source."""

import re
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from types import MappingProxyType

if Path(__file__).is_file():
    _scanner = Path(__file__).resolve().parent.parent / "header-index"
    if _scanner.is_dir():
        sys.path.insert(0, str(_scanner))

from header_symbols import LEX, NAME, iter_symbols

TABLE_ID = 149
FIRST_SLOT_COLUMN = 3
_SIGNATURE = re.compile(r"\s*(void|int)\s+([A-Za-z_]\w*)\s*\(([^()]*)\)\s*;?\s*")
_PARAMETER = re.compile(r"(?:int(?:\s+[A-Za-z_]\w*)?|void\s*\*(?:\s*[A-Za-z_]\w*)?)")
_INTEGER = re.compile(r"[0-9]+")
_DIRECTIVE = re.compile(rf"[ \t]*#[ \t]*({NAME})[ \t]*(.*)")
_MACRO = re.compile(rf"({NAME})(.*)")
_STANDALONE = re.compile(rf"[ \t]*({NAME})[ \t]*")
_LOGICAL_LINE = re.compile(r"(?:[^\n]*\\\r?\n)*[^\n]*(?:\n|$)")


def _field(cells, column):
    return cells[column] if column < len(cells) else None


def _integer(raw):
    return int(raw) if raw is not None and _INTEGER.fullmatch(raw) else None


def _signature(text):
    """Recognize the actual int/void-pointer callback declarations in table 149."""
    match = _SIGNATURE.fullmatch(text or "")
    if match is None:
        return None
    result, name, args = match.groups()
    parameters = []
    for arg in args.split(",") if args.strip() else ():
        parameter = arg.strip()
        if _PARAMETER.fullmatch(parameter) is None:
            return None
        parameters.append("void*" if parameter.startswith("void") else "int")
    return result, name, tuple(parameters)


def _without_empty_annotation_lines(text):
    """Blank standalone uses of an empty macro established earlier in this file."""
    def mask(token):
        marker = " " if token[0].startswith("/") else "~"
        return re.sub(r"[^\r\n]", marker, token[0])

    code = LEX.sub(mask, text)
    active = set()
    seen = set()
    depth = 0
    pieces = []
    position = 0
    for logical in _LOGICAL_LINE.finditer(text):
        line = code[logical.start():logical.end()].rstrip("\r\n")
        continued = "\n" in line
        directive = _DIRECTIVE.fullmatch(line.split("\n", 1)[0].rstrip("\r"))
        if directive:
            command, argument = directive.groups()
            if command in {"if", "ifdef", "ifndef"}:
                depth += 1
            elif command == "endif":
                depth = max(depth - 1, 0)
            elif command in {"include", "include_next", "import"}:
                active.clear()
            elif command in {"define", "undef"} and (macro := _MACRO.fullmatch(argument)):
                name, body = macro.groups()
                active.discard(name)
                if command == "define" and depth == 0 and name not in seen and not (continued or body.strip()):
                    active.add(name)
                seen.add(name)
            continue
        token = _STANDALONE.fullmatch(line)
        if token and token[1] in active:
            start = logical.start() + token.start(1)
            stop = logical.start() + token.end(1)
            pieces.extend((text[position:start], " " * (stop - start)))
            position = stop
    return "".join(pieces) + text[position:]


@dataclass(frozen=True)
class Slot:
    slot: int
    column: int
    declaration: str | None
    function: str | None
    signature: tuple | None
    player_argument_raw: str | None
    player_argument_position: int | None
    issues: tuple[str, ...]


@dataclass(frozen=True)
class Registration:
    path: str
    line: int
    row_key: int | None
    script_key: str | None
    permission_raw: str | None
    raw_fields: tuple
    issues: tuple[str, ...]
    invalid_slots: tuple[int, ...]


def _slot(header, player_arguments, column):
    declaration = _field(header, column)
    signature = _signature(declaration)
    player_raw = _field(player_arguments, column)
    player_position = _integer(player_raw)
    issues = []
    if signature is None:
        issues.append("unsupported_declaration" if declaration else "missing_declaration")
    if player_position is None or (signature and player_position > len(signature[2])):
        issues.append("invalid_player_argument")
    return Slot(column - FIRST_SLOT_COLUMN, column, declaration,
                signature[1] if signature else None, signature, player_raw, player_position, tuple(issues))


def _registration(row, slots, width):
    cells = row.cells
    key = _integer(_field(cells, 0))
    script = _field(cells, 2)
    issues = []
    if key is None:
        issues.append("invalid_row_key")
    if not script or script != script.strip() or any(c in script for c in ("/", "\\", "\0")):
        issues.append("invalid_script_key")
    permission = _field(cells, 1)
    if _integer(permission) is None:
        issues.append("invalid_permission")
    if len(cells) != width:
        issues.append("wrong_column_count")
    invalid_slots = tuple(slot.slot for slot in slots if _field(cells, slot.column) not in ("0", "1"))
    return Registration(row.path, row.line, key, script, permission, cells, tuple(issues), invalid_slots)


class ScriptRegistration:
    """Join registered callback declarations to resident source candidates."""

    def __init__(self, table, scripts):
        if not table.members:
            raise ValueError("table 149 has no loaded member")
        if len(table.records) < 3:
            raise ValueError("table 149 requires a declaration row, an argument row and registrations")
        header, arguments, *registrations = table.records
        if table.registration.first_record != 0 or _field(header.cells, 0) != "**id":
            raise ValueError("table 149 lacks the declaration row at physical record 0")
        if _field(arguments.cells, 2) != "iPlayerID位置":
            raise ValueError("table 149 lacks the player-argument row at physical record 1")
        self.sources = tuple(table.members)
        self.metadata_lines = (header.line, arguments.line)
        self.slots = tuple(_slot(header.cells, arguments.cells, column)
                           for column in range(FIRST_SLOT_COLUMN, len(header.cells)))
        self.rows = tuple(_registration(row, self.slots, len(header.cells)) for row in registrations)
        by_key = defaultdict(list)
        for row in self.rows:
            if row.script_key is not None:
                by_key[row.script_key].append(row)
        self.by_script = MappingProxyType({key: tuple(rows) for key, rows in by_key.items()})
        self._scripts = dict(scripts)
        paths = defaultdict(list)
        for path in sorted(self._scripts):
            source = PurePosixPath(path)
            if source.suffix == ".c":
                paths[source.stem].append(path)
        self.paths = MappingProxyType({key: tuple(value) for key, value in paths.items()})

        @lru_cache(maxsize=None)
        def functions(path):
            text = _without_empty_annotation_lines(self._scripts[path].text)
            return tuple(row for row in iter_symbols(text) if row[1] == "function")

        self._functions = functions

    @classmethod
    def from_world(cls, world):
        return cls(world.main.manager.table(TABLE_ID), world.scripts)

    def slot(self, index):
        if type(index) is not int or not 0 <= index < len(self.slots):
            raise IndexError(f"unknown table 149 callback slot {index!r}")
        return self.slots[index]

    def _sources_for(self, root, slot):
        pending = [root]
        seen = set()
        symbols = []
        unavailable = []
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            unit = self._scripts[path]
            children = []
            for include in unit.includes:
                if include.candidate in self._scripts:
                    children.append(include.candidate)
                else:
                    unavailable.append({"path": path, "line": include.line,
                                        "operand": include.operand, "candidate": include.candidate})
            pending.extend(reversed(children))
            if slot.function is None:
                continue
            for line, _, name, text, note in self._functions(path):
                if name != slot.function:
                    continue
                context = note.split(" | ", 1)[0]
                signature = _signature(text)
                symbols.append({"path": path, "line": line, "function": name, "declaration": text,
                                "definition": context == "定义", "context": context,
                                "signature_matches": signature == slot.signature})
        count = sum(symbol["signature_matches"] and symbol["definition"] for symbol in symbols)
        if slot.signature is None:
            status = "unsupported_declaration"
        elif count > 1:
            status = "multiple_definitions"
        elif count == 1:
            status = "definition_found"
        elif any(symbol["signature_matches"] for symbol in symbols):
            status = "declaration_only"
        elif symbols:
            status = "signature_mismatch"
        else:
            status = "function_missing"
        return {"script_path": root, "status": status, "symbols": symbols, "unavailable_includes": unavailable}

    def query(self, script_key, slot):
        """Report all rows and all matching physical C paths for a module key and slot."""
        entry = self.slot(slot)
        registrations = []
        for row in self.by_script.get(script_key, ()):
            flag = _field(row.raw_fields, entry.column)
            state = {"0": "disabled", "1": "enabled", None: "missing_flag"}.get(flag, "invalid_flag")
            registrations.append({**asdict(row), "flag_raw": flag, "flag_status": state})
        paths = self.paths.get(script_key, ())
        source_status = "missing" if not paths else ("unique" if len(paths) == 1 else "multiple")
        return {"scope": "static_registration_and_source", "table_id": TABLE_ID,
                "script_key": script_key, "slot": asdict(entry), "registration_rows": registrations,
                "source_status": source_status,
                "source_candidates": [self._sources_for(root, entry) for root in paths]}

    def summary(self):
        enabled_keys = set()
        invalid_enabled = []
        for row in self.rows:
            if "1" not in row.raw_fields[FIRST_SLOT_COLUMN:]:
                continue
            if "invalid_script_key" in row.issues:
                invalid_enabled.append({"path": row.path, "line": row.line,
                                        "row_key": row.row_key, "script_key": row.script_key})
            else:
                enabled_keys.add(row.script_key)
        return {"slots": len(self.slots), "registration_rows": len(self.rows),
                "distinct_script_keys": len(self.by_script),
                "duplicate_registration_keys": sorted(key for key, rows in self.by_script.items() if len(rows) > 1),
                "keys_with_multiple_source_paths": sorted(key for key in self.by_script if len(self.paths.get(key, ())) > 1),
                "enabled_keys_without_source": sorted(enabled_keys - self.paths.keys()),
                "enabled_rows_with_invalid_script_key": invalid_enabled,
                "rows_with_issues": sum(bool(row.issues or row.invalid_slots) for row in self.rows)}
