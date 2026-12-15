"""Index the archived source dependencies of configured startup requests."""

from collections import Counter, defaultdict
from pathlib import PurePosixPath

from text_resources import LITERAL


def _requests(projection):
    for scene in projection["scenes"]:
        scene_id = scene["scene_id"]
        yield {"scope": "scene", "scene_id": scene_id, "area_id": None}, scene["scene_request"]
        for area in scene["area_requests"]:
            yield {"scope": "area", "scene_id": scene_id, "area_id": area["area_id"]}, area
    if request := projection["server_request"]:
        yield {"scope": "server", "scene_id": None, "area_id": None}, request


def _include_status(include, scripts, visible_paths, source_errors):
    path = include.candidate
    if path in scripts:
        return "resolved"
    if path is None:
        return "outside_script_root" if LITERAL.fullmatch(include.operand) else "unresolved_operand"
    if f"script/{path}" in source_errors:
        return "source_unreadable"
    if visible_paths is not None:
        return "source_not_indexed" if path in visible_paths else "missing"
    return "not_loaded"


def describe_include(include, scripts, paths, source_errors, by_name, by_folded_path):
    literal = LITERAL.fullmatch(include.operand)
    raw_path = (literal[1] or literal[2]) if literal else None
    name = PurePosixPath(raw_path.replace("\\", "/")).name.lower() if raw_path else ""
    candidate = include.candidate
    return {"line": include.line, "operand": include.operand, "candidate": candidate,
            "status": _include_status(include, scripts, paths, source_errors),
            "other_same_basename_members": [path for path in by_name.get(name, ()) if path != candidate],
            "other_casefold_path_members": [path for path in by_folded_path.get((candidate or "").lower(), ())
                                           if path != candidate]}


def include_path_indexes(paths):
    by_name, by_folded_path = defaultdict(list), defaultdict(list)
    for path in sorted(paths):
        by_name[PurePosixPath(path).name.lower()].append(path)
        by_folded_path[path.lower()].append(path)
    return by_name, by_folded_path


def _closure(root, files):
    """Visit each source once per root, retaining all original include occurrences in files."""
    order = [root]
    seen = {root}
    active = {root}
    pending = [(root, iter(files[root]["includes"]))]
    unresolved, cycles = [], []
    while pending:
        path, includes = pending[-1]
        edge = next(includes, None)
        if edge is None:
            pending.pop()
            active.remove(path)
            continue
        target = edge["candidate"]
        if edge["status"] != "resolved":
            unresolved.append({"source": path, **edge})
        elif target in active:
            cycles.append({"source": path, "line": edge["line"], "candidate": target})
        elif target not in seen:
            seen.add(target)
            active.add(target)
            order.append(target)
            pending.append((target, iter(files[target]["includes"])))
    return {"files_in_first_visit_order": order, "unresolved_edges": unresolved, "cycle_edges": cycles}


def startup_script_dependencies(projection, scripts, sources, *, visible_paths=None, scene_id=None):
    """Return a lexical graph. Runtime compiler results have their own evidence."""
    result = {"scope": "static_configured_startup_dependencies", "requests": [], "roots": {}, "files": {}}
    if not projection or projection["state"] != "collected":
        return {**result, "state": "script_requests_unavailable"}
    by_name, by_folded_path = include_path_indexes(visible_paths if visible_paths is not None else scripts)
    roots = result["roots"]
    for identity, request in _requests(projection):
        if scene_id is not None and identity["scene_id"] != scene_id:
            continue
        candidates = [item["path"] for item in request.get("source_files", request.get("sources", ()))]
        registration = request.get("selected_registration")
        requested_roots = candidates if registration and registration["flag_value"] == 1 else []
        result["requests"].append({**identity, "phase": request["phase"], "slot": request["slot"],
                                   "connection_key": request.get("connection_key"), "state": request["state"],
                                   "table_row": request.get("source"), "source_paths": candidates,
                                   "selected_registration": registration, "root_paths": requested_roots})
        roots.update(dict.fromkeys(requested_roots))

    files = result["files"]
    source_errors = projection.get("source_errors", {})
    pending = list(reversed(roots))
    while pending:
        path = pending.pop()
        if path in files:
            continue
        script = scripts[path]
        edges = [describe_include(include, scripts, visible_paths, source_errors, by_name, by_folded_path)
                 for include in script.includes]
        files[path] = {"source": sources[path], "encoding": script.encoding, "includes": edges}
        pending.extend(edge["candidate"] for edge in reversed(edges) if edge["status"] == "resolved")
    for root in roots:
        roots[root] = _closure(root, files)
    return {**result, "state": "collected",
            "include_statuses": dict(Counter(edge["status"] for file in files.values() for edge in file["includes"]))}
