"""Scan archived DNM logic records and cross-reference mode-0 site lists."""

from collections import Counter, defaultdict
from pathlib import PurePosixPath

from preload_refresh import configured_host_type, startup_candidates
from resource_mount import describe_member
from scene_resources import decode_dnm, decode_sitelist, dnm_logic_records
from table_loader import TableManager


def mesh_logic_inventory(resources, configuration=None):
    paths = resources.names("scn")
    sites, errors, references = {}, {}, defaultdict(list)
    for path in paths:
        if not (path.endswith("/area/sitelist.txt") and path.count("/") == 2):
            continue
        parent = PurePosixPath(path).parent
        member = resources.read("scn", path)
        try:
            entries, _ = decode_sitelist(member.data)
        except ValueError as exc:
            errors[path] = str(exc)
            continue
        names = [str(parent / (entry["id"] + ".dnm")) for entry in entries]
        sites[path] = names
        for ordinal, name in enumerate(names):
            references[name].append({"list": path, "ordinal": ordinal})

    meshes = {}
    for path in paths:
        if not (path.count("/") == 2 and "/area/" in path and path.endswith(".dnm")):
            continue
        member = resources.read("scn", path)
        try:
            mesh = decode_dnm(member.data)
        except ValueError as exc:
            errors[path] = str(exc)
            continue
        records = list(dnm_logic_records(mesh))
        face_count = len(mesh["faces"])
        counts = Counter(record["face_index"] for record in records if record["face_index"] < face_count)
        effective = {record["face_index"]: record["record_index"] for record in records
                     if record["face_index"] < face_count}
        meshes[path] = {
            "source": describe_member(member), "face_count": face_count, "site_references": references.get(path, []),
            "records": records, "effective_records": effective,
            "repeated_faces": {face: count for face, count in counts.items() if count > 1},
            "invalid_bindings": [record["record_index"] for record in records if record["face_index"] >= face_count],
        }

    configured = []
    host = configured_host_type(configuration)
    if configuration is not None:
        table = TableManager.load(lambda path: resources.read("mb", path), [123]).table(123)
        configured = [{"scene_id": row["scene_id"], "meshes": sites.get(row["directory"] + "/area/sitelist.txt", [])}
                      for row in startup_candidates(table, host) if row["native_route"] == "eligible_for_construction"]
    return {"scope": "offline_mode0_dnm_logic_inventory", "configuration": configuration["entry"] if configuration else None,
            "host_type": host, "startup": configured, "sites": sites, "meshes": meshes, "errors": errors,
            "unavailable_references": sorted(references.keys() - meshes.keys())}
