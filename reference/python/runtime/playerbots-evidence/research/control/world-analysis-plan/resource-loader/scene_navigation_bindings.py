"""Resolve serialized mode-0 references between already loaded scene resources."""

from collections import Counter, defaultdict
import re

from scene_catalog import InvalidSceneComponent, MissingSceneComponent, SceneCatalog
from scene_rectangle_paths import RectanglePaths
from scene_resources import dnm_member


_RECT_BIT = 1 << 63
_MESH_MASK = (1 << 29) - 1
_SITES = "area/sitelist.txt"
_RECTS = "area/recttree.drt"
_DAR = "area/relation.dar"


def sitelist_mesh_key(identifier):
    """Read the two hexadecimal site coordinates and the decimal mesh suffix."""
    match = re.fullmatch(r"([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9]+)", identifier)
    if match is None:
        return None
    x, z = (int(match[index], 16) for index in (1, 2))
    raw_suffix = match[3].lstrip("0") or "0"
    if len(raw_suffix) > 10 or int(raw_suffix) >= 2**31:
        return None
    return ((((x << 4) | z) & 0x1ff) << 20) | (int(raw_suffix) & 0xfffff)


def triangle_area_id(mesh_key, face_index, linked):
    return (int(linked) << 62) | (1 << 61) | (mesh_key << 32) | face_index


def navigation_bindings(navigation):
    return bind_components(navigation.entry.scene_id, navigation.components)


def bind_components(scene_id, components, *, audit_rectangles=False):
    tree, dar, site_list = (components.get(path) for path in (_RECTS, _DAR, _SITES))
    sites = site_list["sites"] if site_list is not None else ()
    site_lines = site_list.get("lines_raw", ()) if site_list is not None else ()
    rectangles = RectanglePaths(tree) if tree is not None else None
    meshes = defaultdict(dict)
    site_rows = []
    for index, site in enumerate(sites):
        name = site["id"]
        path = dnm_member(name)
        key = sitelist_mesh_key(name)
        state = "key_unverified" if key is None else "loaded" if path in components else "mesh_unavailable"
        site_rows.append({"site_index": index, "mesh_id": name, "member": path, "state": state,
                          "raw_line": site_lines[index] if index < len(site_lines) else None,
                          "mesh_key_hex": None if key is None else f"0x{key:08x}"})
        if key is not None:
            meshes[key][name] = path

    def endpoint(area_id):
        result = {"area_id_hex": f"0x{area_id:016x}"}
        if area_id & _RECT_BIT:
            if tree is None:
                return {**result, "kind": "rectangle", "state": "recttree_unavailable"}
            state, rectangle = rectangles.lookup(area_id)
            if rectangle is None:
                return {**result, "kind": "rectangle", "state": state}
            index, node = rectangle
            return {**result, "kind": "rectangle", "state": "resolved", "index": index, "xz": [node.x, node.z],
                    "width": node.width, "node_state": node.state, "byte_offset": 3 + index * 16,
                    "trailing_byte": tree.serialized_trailing_bytes[index]}
        key, face = (area_id >> 32) & _MESH_MASK, area_id & 0xffffffff
        result.update(kind="triangle", mesh_key_hex=f"0x{key:08x}", face_index=face)
        if site_list is None:
            return {**result, "state": "sitelist_unavailable"}
        choices = meshes.get(key, {})
        if not choices:
            return {**result, "state": "mesh_key_missing"}
        if len(choices) != 1:
            return {**result, "state": "mesh_key_ambiguous", "mesh_ids": list(choices)}
        (name, path), = choices.items()
        result.update(mesh_id=name, member=path)
        mesh = components.get(path)
        if mesh is None:
            return {**result, "state": "mesh_unavailable"}
        if face >= len(mesh["faces"]):
            return {**result, "state": "face_out_of_range"}
        in_links = face in mesh["links"]
        canonical = triangle_area_id(key, face, in_links)
        position = mesh["links"].index(face) if in_links else None
        return {**result, "state": "resolved", "face_in_link_list": in_links,
                "link_index": position, "link_byte_offset": 27 + 2 * position if position is not None else None,
                "canonical_face_id_hex": f"0x{canonical:016x}"}

    relations = dar.serialized_edges if dar is not None else ()
    endpoints = {area_id: endpoint(area_id) for area_id in dict.fromkeys(value for pair in relations for value in pair)}
    rows = [{"index": index, "byte_offset": 3 + 16 * index, "from": endpoints[start], "to": endpoints[end]}
            for index, (start, end) in enumerate(relations)]
    result = {"scope": "offline_mode0_relation_bindings", "scene_id": scene_id,
              "sites": site_rows, "endpoint_statuses": dict(Counter(item["state"] for item in endpoints.values())),
              "relations": rows if dar is not None else None}
    if audit_rectangles:
        result["rectangle_paths"] = rectangles.audit() if rectangles is not None else None
    return result


def inspect_bindings(catalog, scene_id, *, audit_rectangles=False):
    """Read the three index files independently so absent members remain visible."""
    entry = catalog.lookup(scene_id)
    components, reads = {}, []

    def read(path):
        try:
            components[path] = catalog.load_component(scene_id, path)
        except (InvalidSceneComponent, MissingSceneComponent) as exc:
            state = exc.reason if isinstance(exc, MissingSceneComponent) else "invalid_component"
            reads.append({"path": path, "state": state, "detail": str(exc)})
        else:
            reads.append({"path": path, "state": "loaded",
                          "source": dict(catalog.sources["scn", f"{entry.directory}/{path}"])})

    for path in (_SITES, _RECTS, _DAR):
        read(path)
    if _SITES in components:
        for mesh in dict.fromkeys(site["id"] for site in components[_SITES]["sites"]):
            read(dnm_member(mesh))
    return {**bind_components(scene_id, components, audit_rectangles=audit_rectangles),
            "scope": "offline_independent_relation_components",
            "directory": entry.directory, "resource_reads": reads}


def audit_configured_relations(resources, configuration):
    from preload_refresh import configured_host_type, startup_candidates
    from world_data import TableSet

    table_set = TableSet.load(resources, "mb", (123,))
    table = table_set.manager.table(123)
    host = configured_host_type(configuration)
    if host["status"] != "known":
        raise ValueError(f"cannot determine configured host type: {host['status']}")
    if table_set.missing_members or not table.members:
        raise ValueError("scene table 123 has missing members")

    catalog = SceneCatalog(resources, table_set.manager)
    scenes, totals, all_statuses = [], Counter(), Counter()
    candidates = startup_candidates(table, host)
    for candidate in candidates:
        if candidate["native_route"] == "host_gate_unresolved":
            raise ValueError(f"scene route unresolved at table row {candidate['scene_row']}")
        if candidate["native_route"] != "eligible_for_construction":
            continue
        report = inspect_bindings(catalog, candidate["scene_id"], audit_rectangles=True)
        relations = report["relations"]
        complete = relations is not None and all(row["state"] == "loaded" for row in report["resource_reads"])
        pairs = [(row["from"]["area_id_hex"], row["to"]["area_id_hex"]) for row in relations or ()]
        pair_set = set(pairs)
        endpoints = {endpoint["area_id_hex"]: endpoint for row in relations or ()
                     for endpoint in (row["from"], row["to"])}
        counts = {
            "pointed_meshes": len(report["sites"]),
            "directed_records": len(relations) if relations is not None else None,
            "duplicate_records": len(pairs) - len(pair_set) if relations is not None else None,
            "nonreciprocal_records": sum((target, source) not in pair_set for source, target in pairs)
            if relations is not None else None,
            "triangle_endpoints": sum(row["kind"] == "triangle" for row in endpoints.values()),
            "rectangle_endpoints": sum(row["kind"] == "rectangle" for row in endpoints.values()),
            "unresolved_endpoints": sum(row["state"] != "resolved" for row in endpoints.values()),
        }
        totals.update({key: value for key, value in counts.items() if value is not None})
        all_statuses.update(report["endpoint_statuses"])
        scenes.append({"scene_id": report["scene_id"], "directory": report["directory"],
                       "state": "loaded" if complete else "incomplete", **counts,
                       "endpoint_statuses": report["endpoint_statuses"], "rectangle_paths": report["rectangle_paths"],
                       "unavailable_members": [row for row in report["resource_reads"] if row["state"] != "loaded"]})
    return {"scope": "offline_configured_relation_audit", "configuration": configuration["entry"],
            "world_root": configuration["world_root_in_payload"], "host_type": host,
            "scene_count": len(scenes), "totals": dict(totals), "endpoint_statuses": dict(all_statuses),
            "scenes": scenes}
