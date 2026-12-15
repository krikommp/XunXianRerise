"""Audit effective source bytes and lexical preprocessor structure across a script mount."""

from collections import Counter
from pathlib import PurePosixPath
import re

from resource_mount import describe_member
from startup_script_dependencies import describe_include, include_path_indexes
from text_resources import script_logical_lines
from world_data import load_script_sources


DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*([A-Za-z_]\w*)\b(.*)$")
IDENTIFIER = re.compile(r"[A-Za-z_]\w*", re.ASCII)
OPEN_CONDITIONS = {"if", "ifdef", "ifndef"}
TERMINAL_ENDIF = re.compile(r""" "(?:\\.|[^"\\])*" | '(?:\\.|[^'\\])*' | (?P<end>\#[ \t]*endif[ \t]*$) """, re.X)


def _definition_tail(operand):
    for token in TERMINAL_ENDIF.finditer(operand):
        if token["end"] is not None:
            return operand[:token.start()].rstrip(), token["end"].rstrip()
    return operand, None


def _preprocessor_context(text):
    directives, conditions, stack, errors = [], {}, [], []
    first, second, last = None, None, None
    outer_close = None
    outer_has_alternative = False

    def close_condition(number):
        nonlocal outer_close
        if not stack:
            errors.append({"line": number, "state": "unexpected_end"})
        elif stack.pop()["opening"] == first and not stack:
            outer_close = number

    for number, content in script_logical_lines(text):
        if not content.strip():
            continue
        directive = DIRECTIVE.match(content)
        record = None
        if directive:
            kind, operand = directive[1], directive[2].strip()
            operand, inline_end = _definition_tail(operand) if kind == "define" else (operand, None)
            record = {"line": number, "directive": kind, "operand": operand}
            if kind != "include":
                directives.append(record)
            if kind in OPEN_CONDITIONS:
                stack.append({"opening": record, "branch": record})
            elif kind in ("elif", "else"):
                if not stack or stack[-1]["branch"]["directive"] == "else":
                    errors.append({"line": number, "state": "unexpected_alternative"})
                else:
                    outer_has_alternative |= len(stack) == 1 and stack[0]["opening"] == first
                    stack[-1] = {"opening": stack[-1]["opening"], "branch": record}
            elif kind == "endif":
                close_condition(number)
            elif kind == "include":
                conditions[number] = list(stack)
            if inline_end is not None:
                directives.append({"line": number, "directive": "endif", "operand": "", "inline_raw": inline_end})
                close_condition(number)
        last = number
        if first is None:
            first = record or {"line": number, "directive": None}
        elif second is None:
            second = record or {"line": number, "directive": None}

    errors.extend({"line": entry["opening"]["line"], "state": "unclosed_condition"} for entry in stack)
    guard = None
    if (first and first["directive"] == "ifndef" and IDENTIFIER.fullmatch(first["operand"])
            and second and second["directive"] == "define" and not outer_has_alternative
            and outer_close == last and not errors):
        macro = IDENTIFIER.match(second["operand"])
        if macro and macro[0] == first["operand"] and not second["operand"][macro.end():].startswith("("):
            guard = {"macro": macro[0], "opening_line": first["line"], "definition_line": second["line"],
                     "closing_line": outer_close}
    return conditions, directives, errors, guard


def script_source_inventory(resources):
    scripts, sources, source_errors = load_script_sources(resources)
    inventory = set(resources.names("script"))
    by_name, by_folded_path = include_path_indexes(inventory)
    files, overrides, modules = {}, {}, {}
    directory_counts, include_counts, conditional_counts = Counter(), Counter(), Counter()
    for path, script in scripts.items():
        conditions, directives, errors, guard = _preprocessor_context(script.text)
        physical = PurePosixPath(path)
        directory_counts[physical.parts[0] if len(physical.parts) > 1 else "."] += 1
        if physical.suffix.lower() == ".c":
            modules.setdefault(physical.stem.lower(), []).append(path)
        edges = []
        for include in script.includes:
            edge = describe_include(include, scripts, inventory, source_errors, by_name, by_folded_path)
            context = conditions[include.line]
            edge["conditions"] = context
            edges.append(edge)
            include_counts[edge["status"]] += 1
            conditional_counts["conditional" if context else "unconditional"] += 1
        source = sources[path]
        files[path] = {"source": source, "encoding": script.encoding, "includes": edges,
                       "preprocessor_directives": directives, "conditional_errors": errors,
                       "include_guard": guard}
        if source["source"] == "disk":
            try:
                hidden = resources.read_packed("script", path)
            except FileNotFoundError:
                continue
            overrides[path] = {"effective": source, "packed": {
                **describe_member(hidden), "root_block": hidden.root_block}}

    return {"scope": "static_script_source_inventory", "files": files, "source_errors": source_errors,
            "source_count": len(files), "directory_counts": dict(directory_counts),
            "include_statuses": dict(include_counts), "include_condition_counts": dict(conditional_counts),
            "duplicate_module_names": {name: paths for name, paths in modules.items() if len(paths) > 1},
            "loose_overrides": overrides}
