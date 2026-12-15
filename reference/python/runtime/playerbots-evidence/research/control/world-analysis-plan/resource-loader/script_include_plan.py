"""Project include opens under an explicit initial set of preprocessor macro names."""

from script_source_inventory import IDENTIFIER


def script_include_plan(inventory, entry, predefined=()):
    files = inventory["files"]
    macros = set(predefined)
    if any(IDENTIFIER.fullmatch(name) is None for name in macros):
        raise ValueError("predefined macro names must be identifiers")
    result = {"scope": "offline_script_include_plan", "entry": entry, "initial_macros": sorted(macros),
              "opens": []}
    if entry not in files:
        return {**result, "state": "entry_unavailable"}
    failure = None

    def visit(path, depth):
        nonlocal failure
        file = files[path]
        active = True
        conditions = []
        statements = [*file["preprocessor_directives"],
                      *({**edge, "directive": "include"} for edge in file["includes"])]
        for item in sorted(statements, key=lambda record: record["line"]):
            kind = item["directive"]
            operand = item["operand"]
            state = None
            if kind in ("ifdef", "ifndef"):
                selected = (operand in macros) == (kind == "ifdef")
                if active and IDENTIFIER.fullmatch(operand) is None:
                    state = "invalid_condition_operand"
                conditions.append((active, selected, False))
                active = active and selected
            elif kind == "else":
                if not conditions or conditions[-1][2]:
                    state = "invalid_else"
                else:
                    parent, selected, _ = conditions[-1]
                    conditions[-1] = parent, selected, True
                    active = parent and not selected
            elif kind == "endif":
                if not conditions:
                    state = "unexpected_endif"
                else:
                    active, _, _ = conditions.pop()
            elif active:
                if kind in ("define", "undef"):
                    name = IDENTIFIER.match(operand) if kind == "define" else IDENTIFIER.fullmatch(operand)
                    if name is None:
                        state = "invalid_macro_operand"
                    elif kind == "undef":
                        macros.discard(name[0])
                    elif name[0] in macros:
                        state = "macro_already_defined"
                    else:
                        macros.add(name[0])
                elif kind == "include":
                    target = item["candidate"]
                    if not operand.startswith('"'):
                        state = "unsupported_include_operand"
                    elif item["status"] != "resolved":
                        state = item["status"]
                    else:
                        guard = files[target]["include_guard"]
                        result["opens"].append({"source": path, "line": item["line"], "path": target,
                                                "resource": files[target]["source"],
                                                "guard_body_expected": guard["macro"] not in macros if guard else None})
                        if depth >= 512:
                            state = "include_depth_limit"
                        else:
                            visit(target, depth + 1)
                            if failure is not None:
                                return
                else:
                    state = "unsupported_directive"
            elif kind in ("if", "elif"):
                # These tokens may change the nesting model even in a skipped branch.
                state = "unsupported_conditional"
            if state:
                failure = {"source": path, "line": item["line"], "directive": kind, "state": state}
                return
        if conditions:
            failure = {"source": path, "state": "unclosed_condition"}

    visit(entry, 0)
    return {**result, "state": "partial" if failure else "projected", "failure": failure,
            "final_macros": sorted(macros)}
