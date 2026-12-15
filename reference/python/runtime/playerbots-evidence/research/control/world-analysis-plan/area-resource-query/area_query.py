"""Join offline scene, area, named refresh and XML mark records."""

import argparse
import hashlib
import json
import math
import sys
from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from xml.etree.ElementTree import Element

# Add repository siblings only for a real source file. A zipapp uses its own modules.
_plan = Path(__file__).resolve().parent.parent
for _folder in ("resource-loader", "batch2-table-loader"):
    if Path(__file__).is_file() and (_plan / _folder).is_dir():
        sys.path.insert(0, str(_plan / _folder))

from resource_mount import WorldResources
from read_table import parse_float, parse_int, resource_path
from scene_resources import load_scene_resource
from table_loader import AmbiguousRow, MissingRow, MissingTable, TableManager
from text_resources import load_refresh

SCENE = 123
AREA = 121
REFRESH_FORMATS = {
    "npc": ("server/area_refresh", "npc-refresh"),
    "still": ("server/still_refresh", "still-refresh"),
}
REFRESH_TEMPLATE_COLUMN = 2
REFRESH_TEMPLATES = {
    "npc": (82, {"name": 0, "level": 2, "fight_ai_id": 3, "fight_attributes_id": 4, "picture_id": 5}),
    "still": (87, {"name": 0, "attributes_id": 2, "picture_id": 3, "mapping_type": 4, "mapping_ids": 5, "stock": 6}),
}
REFRESH_DETAILS = {
    "npc": ("appearance", "picture_id", 83,
            {"name": 0, "model_config": 2, "scale": 4, "species_id": 21, "footprint": 24, "portrait": 26}),
    "still": ("attributes", "attributes_id", 86, {"name": 0, "footprint": 2, "skills": 3}),
}
REFRESH_TEMPLATE_TABLES = tuple(table_id for table_id, _ in REFRESH_TEMPLATES.values()) + tuple(
    table_id for _, _, table_id, _ in REFRESH_DETAILS.values())


class AreaQueryError(ValueError):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


def load_area_tables(resources):
    return TableManager.load(lambda path: resources.read("mb", path), (SCENE, AREA))


def _component(value, label):
    try:
        if resource_path(value) == value and "/" not in value:
            return value
    except (AttributeError, ValueError):
        pass
    raise AreaQueryError("invalid_asset_name", f"{label}: {value!r}")


def _field(fields, column):
    return fields[column] if column < len(fields) else None


def _resource_description(resource):
    return {"source": resource.source, "origin": resource.origin,
            "size_bytes": len(resource.data), "sha256": hashlib.sha256(resource.data).hexdigest()}


def _resource(resources, namespace, path):
    try:
        return resources.read(namespace, path)
    except FileNotFoundError as exc:
        raise AreaQueryError("resource_missing", f"{namespace}/{path}") from exc


def _point(text):
    if text is None or not text.startswith("{") or not text.endswith("}"):
        return None
    try:
        values = [float(token) for token in text[1:-1].split(",")]
    except ValueError:
        return None
    return values if len(values) == 3 and all(map(math.isfinite, values)) else None


def _mark_nodes(root, path):
    if root.tag != "Root" or root.find("./Mark/Nodes") is None:
        raise AreaQueryError("invalid_mark_layout", path)
    return root.findall("./Mark/Nodes/value")


def _marker(number, node, alias):
    position = _point(node.findtext("Pos"))
    return {"node_number": number, "alias": alias, "position": position,
            "position_status": "decoded" if position is not None else "invalid_or_missing",
            "pos_raw": node.findtext("Pos"), "yaw_raw": node.findtext("Yaw"),
            "type_raw": node.findtext("Type"),
            "raw_fields": [{"name": child.tag, "text": child.text or "",
                            "attributes": dict(child.attrib)} for child in node]}


def build_mark_aliases(mark, path="mark.xml"):
    """Index native string keys in XML order, preserving original child fields."""
    by_alias = defaultdict(list)
    for number, node in enumerate(_mark_nodes(mark, path), 1):
        # The native XML string reader supplies an empty string for an absent Alias.
        alias = node.findtext("Alias", "")
        by_alias[alias].append(_marker(number, node, alias))
    return {alias: tuple(markers) for alias, markers in by_alias.items()}


def marker_at_ordinal(group, index):
    if type(index) is not int:
        raise TypeError("marker index must be an integer")
    # Native loading inserts each same-name point at the head of its list.
    return deepcopy(group[-index - 1]) if 0 <= index < len(group) else None


@dataclass(frozen=True)
class _Location:
    scene: dict
    area: dict
    refresh_path: str
    mark_path: str
    expected_kind: str


def _resolve(tables, scene_id, area_id, kind):
    if kind not in REFRESH_FORMATS:
        raise AreaQueryError("invalid_refresh_kind", str(kind))
    try:
        scene = tables.table(SCENE).row(scene_id)
        area = tables.table(AREA).row(area_id)
    except MissingRow as exc:
        raise AreaQueryError("table_row_missing", str(exc)) from exc
    except AmbiguousRow as exc:
        raise AreaQueryError("table_row_ambiguous", str(exc)) from exc
    owner_ids = tables.value(AREA, area_id, 16)
    if not isinstance(owner_ids, list) or any(type(value) is not int for value in owner_ids):
        raise AreaQueryError("invalid_area_scenes", f"area {area_id}, table 121 column 16")
    if scene_id not in owner_ids:
        raise AreaQueryError("area_scene_mismatch", f"area {area_id} lists scenes {owner_ids}, requested {scene_id}")

    directory = _component(_field(scene.cells, 0), "scene directory")
    area_alias = _component(_field(area.cells, 2), "area alias")
    folder, expected_kind = REFRESH_FORMATS[kind]
    return _Location(
        scene={"id": scene_id, "map": directory, "name": _field(scene.cells, 18),
               "source_line": scene.line, "raw_fields": list(scene.cells)},
        area={"id": area_id, "name": _field(area.cells, 0), "alias": area_alias,
              "scene_ids": owner_ids, "portal_raw": _field(area.cells, 17),
              "source_line": area.line, "raw_fields": list(area.cells)},
        refresh_path=f"{folder}/{area_alias}.txt",
        mark_path=f"{directory}/mark.xml",
        expected_kind=expected_kind,
    )


def _refresh_records(refresh, location, refresh_key):
    if refresh.kind != location.expected_kind:
        raise AreaQueryError("unexpected_refresh_layout", location.refresh_path)
    records = refresh.by_id.get(refresh_key)
    if not records:
        raise AreaQueryError("refresh_key_missing", f"{location.refresh_path} row key {refresh_key}")
    return records


def _join(tables, location, kind, refresh_key, records, find_marks, refresh_source, mark_source):
    results = []
    for row in records:
        alias = _field(row.cells, 7)
        matches = list(find_marks(alias)) if alias else []
        status = "matched" if matches else ("alias_not_found" if alias else "alias_missing")
        results.append({"first_line": row.first_line, "last_line": row.last_line,
                        "raw_fields": list(row.cells), "marker_alias": alias,
                        "match_status": status, "markers": matches})
    return {"scope": "offline_data_association", "refresh_kind": kind, "refresh_key": refresh_key,
            "scene": location.scene, "area": location.area,
            "source_files": deepcopy({"index": dict(tables.index),
                                      "scene_table": tables.table(SCENE).members,
                                      "area_table": tables.table(AREA).members,
                                      "refresh": refresh_source, "marks": mark_source}),
            "refresh_path": location.refresh_path, "mark_path": location.mark_path, "records": results}


def _definition_reference(table, table_info, raw, columns, *, empty_to_zero=False):
    result = {"raw": raw, "id": None}
    if raw is None:
        return {**result, "status": "column_missing"}
    if raw == "" and not empty_to_zero:
        return {**result, "status": "empty_reference"}
    if raw == "":
        result["conversion"] = "empty_to_zero"
    try:
        key = parse_int(raw) if raw else 0
    except ValueError:
        return {**result, "status": "invalid_reference"}
    result["id"] = key
    if table is None or not table.members:
        return {**result, "status": "table_unavailable"}
    if table.registration.key_column != 1:
        return {**result, "status": "unexpected_key_column"}
    try:
        row = table.row(key)
    except AmbiguousRow:
        return {**result, "status": "row_ambiguous"}
    except MissingRow:
        status = "row_unverified" if table_info["missing_members"] else "row_missing"
        return {**result, "status": status}
    return {**result, "status": "found", "definition": {
        "path": row.path, "line": row.line,
        "fields": {name: {"column": col, "raw": _field(row.cells, col)} for name, col in columns.items()},
    }}


def _still_footprint(attributes):
    status = attributes["status"]
    if status == "row_missing":
        return {"status": "missing_row_default", "value": 0.0}
    if status != "found":
        return {"status": "unverified", "value": None}
    raw = attributes["definition"]["fields"]["footprint"]["raw"]
    if raw is None:
        return {"status": "field_missing", "value": None}
    if raw == "":
        return {"status": "empty_field_default", "value": 0.0}
    try:
        value = parse_float(raw)
    except (ValueError, OverflowError):
        return {"status": "invalid_field", "value": None}
    return {"status": "from_attribute", "value": value}


def add_refresh_templates(result, main):
    """Attach definition rows from the same closed world snapshot."""
    kind = result["refresh_kind"]
    table_id, columns = REFRESH_TEMPLATES[kind]
    table_info = main.table_info(table_id)
    table = main.manager.tables.get(table_id)
    result["template_table"] = table_info
    detail_name, source_field, detail_id, detail_columns = REFRESH_DETAILS[kind]
    detail_info = main.table_info(detail_id)
    detail_table = main.manager.tables.get(detail_id)
    result[f"{detail_name}_table"] = detail_info
    for row in result["records"]:
        raw = _field(row["raw_fields"], REFRESH_TEMPLATE_COLUMN)
        candidates = [_definition_reference(table, table_info, token, columns) for token in raw.split("*")] if raw else []
        for candidate in candidates:
            if candidate["status"] != "found":
                continue
            source = candidate["definition"]["fields"][source_field]
            detail = {"column": source["column"], **_definition_reference(
                detail_table, detail_info, source["raw"], detail_columns, empty_to_zero=kind == "still")}
            if kind == "still":
                detail["footprint"] = _still_footprint(detail)
            candidate[detail_name] = detail
        status = "column_missing" if raw is None else ("empty_reference" if raw == "" else "listed")
        row["templates"] = {"column": REFRESH_TEMPLATE_COLUMN, "raw": raw, "status": status, "candidates": candidates}
    return result


def query_area(resources, tables, scene_id, area_id, kind, refresh_key):
    location = _resolve(tables, scene_id, area_id, kind)
    refresh_resource = _resource(resources, "mb", location.refresh_path)
    refresh = load_refresh(location.refresh_path, refresh_resource.data)
    records = _refresh_records(refresh, location, refresh_key)
    mark_resource = _resource(resources, "scn", location.mark_path)
    nodes = _mark_nodes(load_scene_resource(location.mark_path, mark_resource.data), location.mark_path)

    def find_marks(alias):
        return (_marker(number, node, alias) for number, node in enumerate(nodes, 1)
                if node.findtext("Alias") == alias)

    return _join(tables, location, kind, refresh_key, records, find_marks,
                 _resource_description(refresh_resource), _resource_description(mark_resource))


class ResidentArea:
    """Query WorldData and selected scene marks without keeping a resource mount."""

    def __init__(self, world, marks_by_scene, *, sources=None):
        """Accept scene IDs mapped to decoded Elements or build_mark_aliases results.

        Optional sources map (namespace, path) to already captured resource descriptions.
        """
        self._tables = world.main.manager
        self._refresh = dict(world.refresh)
        self._other_named = dict(world.other_named)
        self._named_errors = world.errors
        self._named_sources = world.named_refresh_sources
        self._sources = deepcopy(dict(sources or {}))
        self._marks = {}
        self._default_scene = next(iter(marks_by_scene)) if len(marks_by_scene) == 1 else None
        aliases_by_input = {}
        for scene_id, mark in marks_by_scene.items():
            scene = self._tables.table(SCENE).row(scene_id)
            directory = _component(_field(scene.cells, 0), "scene directory")
            identity = id(mark)
            if identity not in aliases_by_input:
                aliases_by_input[identity] = (build_mark_aliases(mark, f"{directory}/mark.xml")
                                              if isinstance(mark, Element) else deepcopy(dict(mark)))
            self._marks[scene_id] = aliases_by_input[identity]

    @classmethod
    def from_world(cls, world, scene_id, mark, *, sources=None):
        """Bind one scene's decoded mark XML for query(area_id, kind, key)."""
        return cls(world, {scene_id: mark}, sources=sources)

    @classmethod
    def from_scene_catalog(cls, world, catalog, scene_ids, *, sources=None):
        """Use SceneCatalog's decoded marks; reuse maps shared by selected scene IDs."""
        by_directory = {}
        marks = {}
        for scene_id in scene_ids:
            entry = catalog.lookup(scene_id)
            row = world.main.manager.table(SCENE).row(scene_id)
            if entry.directory != _field(row.cells, 0):
                raise AreaQueryError("scene_directory_mismatch", str(scene_id))
            if entry.directory not in by_directory:
                by_directory[entry.directory] = catalog.load(scene_id).mark
            marks[scene_id] = by_directory[entry.directory]
        return cls(world, marks, sources=sources)

    def _selected_scene(self, scene_id):
        if scene_id is None:
            scene_id = self._default_scene
        if scene_id is None:
            raise AreaQueryError("scene_id_required", "specify scene_id for an unbound or multi-scene index")
        return scene_id

    def _scene_aliases(self, scene_id):
        try:
            return self._marks[scene_id]
        except KeyError as exc:
            raise AreaQueryError("scene_marks_not_loaded", f"scene {scene_id}") from exc

    def _marker_group(self, alias, scene_id):
        if not isinstance(alias, str):
            raise TypeError("marker alias must be a string; an empty string is a valid key")
        return self._scene_aliases(self._selected_scene(scene_id)).get(alias, ())

    def marker_count(self, alias, *, scene_id=None):
        """Return the number of resident points for an exact string key."""
        return len(self._marker_group(alias, scene_id))

    def marker_at(self, alias, index, *, scene_id=None):
        """Read a zero-based native group index; missing, null or out of range returns None."""
        if type(index) is not int:
            raise TypeError("marker index must be an integer")
        if alias is None:
            return None
        return marker_at_ordinal(self._marker_group(alias, scene_id), index)

    def markers_xml_order(self, alias, *, scene_id=None):
        """Return detached point records in original XML order."""
        return deepcopy(list(self._marker_group(alias, scene_id)))

    def query(self, area_id, kind, key, *, scene_id=None):
        scene_id = self._selected_scene(scene_id)
        location = _resolve(self._tables, scene_id, area_id, kind)
        refresh = self._refresh.get(location.refresh_path)
        if refresh is None:
            if location.refresh_path in self._other_named:
                raise AreaQueryError("unexpected_refresh_layout", location.refresh_path)
            raise AreaQueryError("resource_missing", f"mb/{location.refresh_path}")
        records = _refresh_records(refresh, location, key)
        aliases = self._scene_aliases(scene_id)
        return _join(self._tables, location, kind, key, records,
                     lambda alias: deepcopy(aliases.get(alias, ())),
                     self._sources.get(("mb", location.refresh_path)),
                     self._sources.get(("scn", location.mark_path)))

    def refresh_route(self, area_id, kind, *, scene_id=None):
        """Return the resident refresh list in physical source order."""
        scene_id = self._selected_scene(scene_id)
        location = _resolve(self._tables, scene_id, area_id, kind)
        path = location.refresh_path
        refresh = self._refresh.get(path)
        route = {"kind": kind, "path": path, "source": self._named_sources.get(path), "rows": []}
        if "mb/" + path in self._named_errors:
            return {**route, "status": "read_failed", "detail": self._named_errors["mb/" + path]}
        if refresh is None:
            other = self._other_named.get(path)
            status = "missing_file"
            if other is not None:
                status = "empty_file" if not other.records else "unexpected_refresh_layout"
            return {**route, "status": status}
        if refresh.kind != location.expected_kind:
            return {**route, "status": "unexpected_refresh_layout"}
        keys = {row.first_line: key for key, matches in refresh.by_id.items() for row in matches}
        lines = [row for row in refresh.table.records[1:] if any(cell.strip() for cell in row.cells)]
        if not lines:
            return {**route, "status": "header_only"}
        joined = _join(self._tables, location, kind, None, lines, lambda alias: (),
                       self._sources.get(("mb", path)), self._sources.get(("scn", location.mark_path)))
        for row in joined["records"]:
            row["refresh_key"] = keys.get(row["first_line"])
        return {**route, "status": "present_rows", "rows": joined["records"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="world archive or unpacked TTYGZS root")
    parser.add_argument("--scene", required=True, type=int)
    parser.add_argument("--area", required=True, type=int)
    parser.add_argument("--kind", choices=REFRESH_FORMATS, required=True)
    parser.add_argument("--key", required=True, type=int)
    args = parser.parse_args()
    try:
        with WorldResources(args.input, namespaces=("mb", "scn")) as store:
            tables = load_area_tables(store)
            result = query_area(store, tables, args.scene, args.area, args.kind, args.key)
    except AreaQueryError as exc:
        print(json.dumps({"error": exc.code, "detail": str(exc)}), file=sys.stderr)
        return 2
    except (MissingTable, OSError, ValueError) as exc:
        print(json.dumps({"error": "read_failed", "detail": str(exc)}), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
