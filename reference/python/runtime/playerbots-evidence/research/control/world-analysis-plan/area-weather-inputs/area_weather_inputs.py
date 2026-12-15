"""Project table 121 weather inputs from the resident scene area sequence."""

from pathlib import Path
import sys

if Path(__file__).is_file():
    _here = Path(__file__).resolve().parent
    if len(_here.parents) > 4:
        _plan = _here.parent
        for _folder, _module in ((_plan / "batch1-table-reader", "read_table.py"),
                                 (_here.parents[4], "dpk_lib.py")):
            if (_folder / _module).is_file():
                sys.path.insert(0, str(_folder))

from read_table import parse_int

AREA_TABLE = 121
ADMIN_TABLE = 122
SCENE_TABLE = 123
AREA_ADMIN_KEY_COLUMN = 11
ADMIN_WEATHER_COLUMN = 9


def _cell(row, column):
    return row.cells[column] if column < len(row.cells) else None


def _location(table, row, column):
    return {"table_id": table, "path": row.path, "line": row.line, "column": column}


def _area_key(row, type_code, raw):
    if row is None:
        return "row_missing", None
    if raw is None:
        return "cell_missing", None
    if type_code != 0:
        return "incompatible_type", None
    if raw == "":
        return "cell_blank", None
    try:
        return "integer", parse_int(raw)
    except ValueError:
        return "invalid_integer", None


def _weather_array(row, type_code):
    raw = _cell(row, ADMIN_WEATHER_COLUMN)
    result = {"source": _location(ADMIN_TABLE, row, ADMIN_WEATHER_COLUMN),
              "declared_type": type_code, "raw": raw}
    if raw is None:
        return {**result, "status": "cell_missing"}
    if type_code != 4:
        return {**result, "status": "incompatible_type"}
    if raw == "":
        return {**result, "status": "empty"}
    try:
        values = tuple(parse_int(part) for part in raw.split("*"))
    except ValueError:
        return {**result, "status": "invalid_integer_array"}
    if len(values) % 2:
        return {**result, "status": "incomplete_pair"}
    return {**result, "status": "nonempty"}


class AreaWeatherInputs:
    """Read the effective table 123 order and raw/typed table 121 cells."""

    def __init__(self, world):
        self.index = world.scene_areas
        self.areas = world.main.manager.tables.get(AREA_TABLE)
        self.scenes = world.main.manager.tables.get(SCENE_TABLE)
        self.administrative = world.main.manager.tables.get(ADMIN_TABLE)
        self.missing_members = tuple(
            path for table in (SCENE_TABLE, AREA_TABLE, ADMIN_TABLE)
            for path in world.main.missing_members.get(table, ())
        )

    @classmethod
    def from_world(cls, world):
        return cls(world)

    def _administrative_row(self, key):
        result = {"table_id": ADMIN_TABLE, "key": key, "source": None, "alias": None, "weather": None}
        table = self.administrative
        if key is None:
            return {**result, "status": "not_queried"}
        if table is None or not table.members:
            return {**result, "status": "table_unavailable"}
        if key in table.ambiguous:
            return {**result, "status": "ambiguous_row"}
        row = table.by_key.get(key)
        if row is None:
            return {**result, "status": "row_missing"}
        return {**result, "status": "found", "source": {"table_id": ADMIN_TABLE,
                "path": row.path, "line": row.line}, "alias": _cell(row, 2),
                "weather": _weather_array(row, table.type_code(ADMIN_WEATHER_COLUMN))}

    def _entry(self, ordinal, area_id, row, type_code):
        raw = _cell(row, AREA_ADMIN_KEY_COLUMN) if row is not None else None
        type_status, key = _area_key(row, type_code, raw)
        lookup_key = 0 if type_status == "cell_blank" else key
        region = self._administrative_row(lookup_key)
        if row is None:
            gate = "skip_missing_area_row"
        elif region["status"] == "row_missing":
            gate = "skip_missing_administrative_row"
        elif region["status"] == "found" and region["weather"]["status"] in {"empty", "nonempty"}:
            gate = "skip_empty_weather_array" if region["weather"]["status"] == "empty" else "weather_array_present"
        else:
            gate = "input_unverified"
        return {"ordinal": ordinal, "area_id": area_id,
                "alias": _cell(row, 2) if row is not None else None,
                "source": _location(AREA_TABLE, row, AREA_ADMIN_KEY_COLUMN) if row is not None else None,
                "duplicate_area_key": area_id in self.areas.ambiguous,
                "type_status": type_status, "administrative_key_raw": raw, "administrative_key": key,
                "administrative_lookup_key": lookup_key, "administrative_region": region,
                "weather_input_gate": gate}

    def query(self, scene_id):
        if type(scene_id) is not int:
            raise ValueError("scene_id must be an integer key")
        type_code = self.areas.type_code(AREA_ADMIN_KEY_COLUMN) if self.areas is not None else None
        sources = {str(table.registration.table_id): [dict(member) for member in table.members]
                   for table in (self.scenes, self.areas, self.administrative) if table is not None}
        output = {"scope": "offline_area_weather_inputs", "scene_id": scene_id, "status": None,
                  "scene_column": 2, "scene_source": None, "sequence_source": None,
                  "scene_folder": None, "scene_type_raw": None,
                  "original_ids": None, "scene_area_raw": None, "effective_ids": (), "entries": [],
                  "area_admin_key_column": AREA_ADMIN_KEY_COLUMN, "admin_weather_column": ADMIN_WEATHER_COLUMN,
                  "declared_type": type_code, "table_sources": sources, "missing_members": self.missing_members,
                  "weather_default_status": "unverified", "weather_selection_status": "unverified"}
        if self.index is None:
            return {**output, "status": "tables_unavailable"}
        if not self.index.valid_schema:
            return {**output, "status": "incompatible_scene_area_schema"}
        if scene_id in self.index.ambiguous_scene_ids:
            return {**output, "status": "ambiguous_scene"}
        scene = self.index.scenes.get(scene_id)
        if scene is None:
            return {**output, "status": "scene_missing"}

        registered = dict(scene.registered)
        entries = [self._entry(ordinal, area_id, registered.get(area_id), type_code)
                   for ordinal, area_id in enumerate(scene.effective_ids)]
        status = "found" if scene.derived or scene.original_ids is not None else "invalid_scene_area_sequence"
        return {**output, "status": status, "scene_source": _location(SCENE_TABLE, scene.scene_row, 2),
                "sequence_source": "area_table" if scene.derived else "scene_table",
                "scene_folder": _cell(scene.scene_row, 0), "scene_type_raw": _cell(scene.scene_row, 3),
                "original_ids": scene.original_ids, "scene_area_raw": _cell(scene.scene_row, 2),
                "effective_ids": scene.effective_ids, "entries": entries}
