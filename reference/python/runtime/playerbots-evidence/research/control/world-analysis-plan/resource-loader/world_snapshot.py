"""Prepare world data and selected scene resources while the input mount is open."""

import sys
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path

from interlocution import InterlocutionStartup
from interlocution_secondary import read_interlocution_secondary
from scene_catalog import COMPONENT_PATHS, NAVIGATION_PATHS, InvalidSceneComponent, LoadedNavigation, MissingSceneComponent
from scene_catalog import SceneCatalog, SceneEntry
from scene_areas import SceneAreas
from scene_door_state import SceneDoorState
from scene_resources import describe_scene_resource, dnm_door_records, dnm_face, dnm_face_logic, dnm_member
from resource_mount import describe_member
from text_resources import DEFAULT_CHARACTER_ENCODING, GOODCHAR_PATH, STARTUP_WHITESPACE
from text_resources import CharacterTable, WordList, decode_badword, decode_goodchar
from world_data import WorldData
from read_table import parse_int
from table_loader import AmbiguousRow, MissingRow, MissingTable

AREA_QUERY = Path(__file__).resolve().parent.parent / "area-resource-query"
if Path(__file__).is_file() and AREA_QUERY.is_dir():
    sys.path.insert(0, str(AREA_QUERY))
from area_query import AreaQueryError, ResidentArea, add_refresh_templates


@dataclass(frozen=True)
class StartupTextInput:
    path: str
    encoding: str
    status: str
    table: CharacterTable | WordList | None = None
    source: dict | None = None

    @classmethod
    def load(cls, resources, path, encoding, decode, empty_status):
        namespace, member_path = path.split("/", 1)
        try:
            member = resources.read(namespace, member_path)
        except FileNotFoundError:
            return cls(path, encoding, "missing")
        except OSError:
            return cls(path, encoding, "read_error")
        source = describe_member(member)
        if not member.data:
            return cls(path, encoding, "empty_file", source=source)
        if namespace == "dynamicmb" and not member.data.partition(b"\n")[0].strip(STARTUP_WHITESPACE):
            return cls(path, encoding, "blank_first_line", source=source)
        try:
            table = decode(member.data, encoding)
        except UnicodeDecodeError:
            return cls(path, encoding, "invalid_encoding", source=source)
        except LookupError:
            return cls(path, encoding, "unsupported_encoding", source=source)
        return cls(path, encoding, "loaded" if table.data_lines else empty_status, table, source)

    def summary(self):
        result = {"path": self.path, "encoding": self.encoding, "status": self.status,
                  "source": self.source}
        if self.table is not None:
            result.update(self.table.summary())
        return result


def startup_integer(manager, table_id, key):
    result = {"table_id": table_id, "key": key, "column": 1}
    try:
        table = manager.table(table_id)
        row = table.row(key)
    except MissingTable:
        return {**result, "status": "table_unavailable"}
    except MissingRow:
        return {**result, "status": "row_missing"}
    except AmbiguousRow:
        return {**result, "status": "row_ambiguous"}
    raw = table.cell(key, 1)[0]
    result.update(row_path=row.path, line=row.line, raw=raw,
                  source=next((member for member in table.members if member["path"] == row.path), None))
    try:
        value = parse_int(raw or "")
    except ValueError:
        return {**result, "status": "invalid_value"}
    return {**result, "status": "loaded", "value": value}


@dataclass
class PreparedScene:
    entry: SceneEntry
    components: dict
    missing: dict
    member_count: int
    area: ResidentArea | None
    mark_source: dict
    navigation: LoadedNavigation | None = None
    navigation_error: dict | None = None
    business_areas: SceneAreas | None = None
    component_errors: dict = field(default_factory=dict)
    navigation_trace: dict | None = None
    door_state: SceneDoorState | None = None

    def prepare_queries(self, world):
        if self.area is None:
            mark = self.components.get("mark", self.components.get("mark.xml"))
            if mark is None:
                raise ValueError(f"scene {self.entry.scene_id} has no loaded mark component")
            sources = world.refresh_sources | self.mark_source
            self.area = ResidentArea.from_world(world, self.entry.scene_id, mark, sources=sources)
        return self.area

    def summary(self):
        result = {"directory": self.entry.directory, "type": self.entry.scene_type,
                "available_files": self.member_count, "missing": self.missing,
                "components": {name: describe_scene_resource(obj) for name, obj in self.components.items()}}
        if self.component_errors:
            result["component_errors"] = self.component_errors
        if self.navigation is not None:
            result["navigation"] = {"status": "loaded", **self.navigation.summary()}
        elif self.navigation_error is not None:
            result["navigation"] = {"status": "failed", **self.navigation_error}
        if self.navigation_trace is not None:
            result["navigation_trace"] = self.navigation_trace
        if self.business_areas is not None:
            result["business_areas"] = self.business_areas.summary()
        return result

    @classmethod
    def from_resource_set(cls, world, nav, mark, mark_source, member_count, attempts):
        entry = nav.entry
        areas = world.scene_areas.scenes.get(entry.scene_id) if world.scene_areas is not None else None
        parts = {"mark": mark, "height": nav.components[COMPONENT_PATHS["height"]]}
        trace = {"attempts": attempts} if attempts is not None else None
        return cls(entry, parts, {}, member_count, None, mark_source, navigation=nav,
                   business_areas=areas, navigation_trace=trace)


@dataclass
class WorldSnapshot:
    data: WorldData
    scenes: dict
    startup_characters: StartupTextInput | None = None
    startup_locale: dict = field(default_factory=dict)
    startup_dynamic_word_switch: dict = field(default_factory=dict)
    startup_word_lists: dict[str, StartupTextInput] = field(default_factory=dict)
    interlocution: InterlocutionStartup | None = None
    interlocution_secondary: dict = field(default_factory=dict)
    configured_preload: dict | None = None
    configured_scenes: list = field(default_factory=list)

    @classmethod
    def _finish(cls, world, scenes, resources, encoding, interlocution_year, configured_preload, configured_scenes):
        locale = startup_integer(world.main.manager, 267, 2)
        interlocution = InterlocutionStartup.load(resources, locate_references=False)
        year = date.today().year if interlocution_year is None else interlocution_year
        secondary = read_interlocution_secondary(resources, interlocution, calendar_year=year)
        opened = (member for row in secondary["registrations"] for member in (row["primary"], *row["secondary"]))
        interlocution = interlocution.locate_references(resources, opened)
        switch = startup_integer(world.dynamic.manager, 22, 154)
        dynamic_path = "dynamicmb/badword.txt"
        dynamic = (StartupTextInput.load(resources, dynamic_path, "GBK", decode_badword, "no_words")
                   if switch.get("value") else StartupTextInput(dynamic_path, "GBK", "skipped"))
        main = StartupTextInput.load(resources, "mb/etc/badword.txt", encoding, decode_badword, "no_words")
        chars = StartupTextInput.load(resources, f"mb/{GOODCHAR_PATH}", encoding, decode_goodchar, "no_characters")
        return cls(world, scenes, chars, locale, switch, {"dynamic": dynamic, "main": main}, interlocution, secondary,
                   configured_preload, configured_scenes)

    @classmethod
    def load(cls, resources, *, scene_ids=(), preload=False, components=("mark", "height"),
             query_scene_ids=(), main_ids=None, dynamic_ids=None, navigation=False,
             character_encoding=DEFAULT_CHARACTER_ENCODING, interlocution_year=None, trace_navigation=False,
             preload_ids=(), preload_host=None, retain_configured_scenes=False):
        """Load once. A snapshot contains data objects and has no file-reading methods."""
        query_ids = tuple(dict.fromkeys(query_scene_ids))
        ids = dict.fromkeys((*scene_ids, *query_ids))
        components = tuple(dict.fromkeys(components))
        needs_catalog = bool(ids or preload or preload_ids)
        if main_ids is not None and needs_catalog:
            main_ids = tuple(dict.fromkeys((*main_ids, 123, 121)))
        if main_ids is not None and preload_host is not None:
            main_ids = tuple(dict.fromkeys((*main_ids, 123, 121, 149)))
        world = WorldData.load(resources, main_ids, dynamic_ids)
        scenes, configured_scenes = {}, []
        route_report = None
        if preload_host is not None:
            from preload_refresh import load_routed_preload, project_preload_scripts

            def retain(candidate, nav, mark, mark_source, member_count, attempts):
                scene = PreparedScene.from_resource_set(world, nav, mark, mark_source, member_count,
                                                        attempts if trace_navigation else None)
                configured_scenes.append((candidate, scene))
                scenes.setdefault(scene.entry.scene_id, scene)

            route_report = load_routed_preload(resources, world.main, preload_host,
                                              retain=retain if retain_configured_scenes else None)
            script_errors = {path: error for path, error in world.errors.items() if path.startswith("script/")}
            project_preload_scripts(route_report, world.main,
                                    lambda: (world.scripts, world.script_sources, script_errors))
        if not needs_catalog:
            return cls._finish(world, scenes, resources, character_encoding, interlocution_year, route_report,
                               configured_scenes)
        catalog = SceneCatalog(resources, world.main.manager)
        if preload or preload_ids:
            candidates = tuple(entry.scene_id for entry in catalog.preload_candidates())
            unknown = sorted(set(preload_ids).difference(candidates))
            if unknown:
                raise ValueError(f"scenes outside the automatic preload candidates: {unknown}")
            ids.update(dict.fromkeys(scene_id for scene_id in candidates if preload or scene_id in preload_ids))
        for scene_id in ids:
            entry = catalog.lookup(scene_id)
            members = catalog.members(scene_id)
            wanted = dict.fromkeys(components)
            if scene_id in query_ids:
                wanted["mark"] = None
            nav = nav_error = None
            trace = None
            if navigation:
                attempts = [] if trace_navigation else None
                try:
                    nav = catalog.load_navigation(scene_id, attempts=attempts)
                except (MissingSceneComponent, InvalidSceneComponent) as exc:
                    reason = exc.reason if isinstance(exc, MissingSceneComponent) else "invalid_component"
                    nav_error = {"path": exc.path, "reason": reason, "detail": str(exc)}
                if attempts is not None:
                    attempted = {item["path"] for item in attempts}
                    trace = {"attempts": attempts}
                    if nav_error is not None:
                        trace["unattempted_fixed_paths"] = [
                            {"path": path, "present": path in members}
                            for path in NAVIGATION_PATHS if path not in attempted
                        ]
                        trace["unattempted_mesh_candidates"] = [
                            path for path in members if path.startswith("area/") and path.count("/") == 1
                            and path.endswith(".dnm") and path not in attempted
                        ]
            loaded, missing, component_errors = {}, {}, {}
            for name in wanted:
                path = COMPONENT_PATHS.get(name, name)
                if nav_error is not None:
                    if path == nav_error["path"]:
                        missing[name] = nav_error["reason"]
                        continue
                    if path in NAVIGATION_PATHS or (path.startswith("area/") and path.endswith(".dnm")):
                        missing[name] = "navigation_failed"
                        continue
                status = catalog.component_status(scene_id, name)
                if status != "available":
                    missing[name] = status
                    continue
                try:
                    loaded[name] = catalog.load_component(scene_id, name)
                except MissingSceneComponent as exc:
                    missing[name] = exc.reason
                except InvalidSceneComponent as exc:
                    component_errors[name] = {"path": exc.path, "reason": "invalid_component", "detail": str(exc)}
            mark_key = ("scn", f"{entry.directory}/mark.xml")
            mark_source = {mark_key: catalog.sources[mark_key]} if "mark" in loaded or "mark.xml" in loaded else {}
            business_areas = world.scene_areas.scenes.get(scene_id) if world.scene_areas is not None else None
            scene = PreparedScene(entry, loaded, missing, len(members), None, mark_source, nav, nav_error,
                                  business_areas, component_errors, trace)
            if scene_id in query_ids and "mark" in loaded:
                try:
                    scene.prepare_queries(world)
                except AreaQueryError as exc:
                    if exc.code != "invalid_mark_layout":
                        raise
                    loaded.pop("mark")
                    component_errors["mark"] = {"path": "mark.xml", "reason": exc.code, "detail": str(exc)}
            scenes[scene_id] = scene
        return cls._finish(world, scenes, resources, character_encoding, interlocution_year, route_report,
                           configured_scenes)

    def scene_definition(self, scene_id, host):
        from preload_refresh import _scene_host_route

        table = self.data.main.manager.table(123)
        row = table.row(scene_id)
        if len(row.cells) <= 3:
            raise ValueError(f"scene {scene_id} is missing its type in {row.path} line {row.line}")
        raw_host = row.cells[37] if len(row.cells) > 37 else None
        return {"scene_id": scene_id, "scene_row": row.line, "scene_row_index": table.records.index(row),
                "scene_table_path": row.path, "directory": row.cells[0], "scene_type": parse_int(row.cells[3]),
                **_scene_host_route(raw_host, table.type_code(37), host)}

    def read_scene_resource_set(self, resources, definition):
        """Prepare a complete resource set. The caller decides whether to register it."""
        from preload_refresh import load_scene_resource_set

        scene = None

        def retain(_candidate, nav, mark, source, member_count, attempts):
            nonlocal scene
            scene = PreparedScene.from_resource_set(self.data, nav, mark, source, member_count, attempts)

        report = load_scene_resource_set(SceneCatalog(resources, entries={}), definition, retain)
        return report, scene

    def reuse_scene_resource_set(self, resident, definition):
        """Build separate scene state over an already decoded directory."""
        entry = SceneEntry(definition["scene_id"], resident.entry.directory, definition["scene_type"])
        navigation = replace(resident.navigation, entry=entry)
        return PreparedScene.from_resource_set(self.data, navigation, resident.components["mark"],
                                               resident.mark_source, resident.member_count, ())

    def _area(self, scene_id):
        scene = self.scenes[scene_id]
        invalid = scene.component_errors.get("mark", scene.component_errors.get("mark.xml"))
        if invalid:
            raise ValueError(invalid["detail"])
        missing = scene.missing.get("mark", scene.missing.get("mark.xml"))
        if missing:
            raise FileNotFoundError(f"{scene.entry.directory}/mark.xml: {missing}")
        return scene.prepare_queries(self.data)

    def query(self, scene_id, area_id, kind, key, *, include_templates=False):
        result = self._area(scene_id).query(area_id, kind, key)
        return add_refresh_templates(result, self.data.main) if include_templates else result

    def first_refresh_dispatch(self, scene_id, area_id, kind, key, candidate_draws, marker_draws, *,
                               direction_draws=None):
        from first_refresh_dispatch import first_refresh_dispatch

        area = self._area(scene_id)
        joined = self.query(scene_id, area_id, kind, key, include_templates=True)
        return first_refresh_dispatch(joined, lambda alias: area.markers_xml_order(alias, scene_id=scene_id),
                                      candidate_draws, marker_draws, navigation=self.scenes[scene_id].navigation,
                                      direction_draws=direction_draws)

    def area_first_refresh(self, scene_id, area_id, objects, doors, seed):
        from first_refresh_dispatch import area_first_refresh

        return area_first_refresh(self._area(scene_id), self.data.main, scene_id, area_id,
                                  self.scenes[scene_id].navigation, objects, doors, seed)

    def point(self, scene_id, alias, index):
        area = self._area(scene_id)
        return {"scene_id": scene_id, "alias": alias, "index": index,
                "count": area.marker_count(alias), "point": area.marker_at(alias, index)}

    def navigation(self, scene_id):
        """Get the loaded mode-0 resource bundle without reopening the archive."""
        scene = self.scenes[scene_id]
        if scene.navigation is None:
            detail = scene.navigation_error["detail"] if scene.navigation_error else f"scene {scene_id}: navigation not loaded"
            raise LookupError(detail)
        return scene.navigation

    def _mesh(self, scene_id, mesh_id):
        navigation = self.navigation(scene_id)
        path = dnm_member(mesh_id)
        if path not in navigation.components:
            raise LookupError(f"mesh {mesh_id!r} was not loaded for scene {scene_id}")
        return navigation.components[path], dict(navigation.sources[path])

    def mesh_doors(self, scene_id, mesh_id):
        mesh, source = self._mesh(scene_id, mesh_id)
        sites = self.navigation(scene_id).components["area/sitelist.txt"]
        prefixes = sites["door_prefixes"].get(mesh_id, ())
        return {"scope": "offline_dnm_door_records", "scene_id": scene_id, "mesh_id": mesh_id,
                "source": source, "doors": dnm_door_records(mesh, prefixes)}

    def mesh_face(self, scene_id, mesh_id, face_index):
        """Read a face and its three directed slots from the resident navigation data."""
        mesh, source = self._mesh(scene_id, mesh_id)
        state = self.scenes[scene_id].door_state
        if state is not None:
            mesh = state.mesh_with_current_neighbors(dnm_member(mesh_id), mesh)
        return {"scope": "offline_dnm_adjacency", "scene_id": scene_id, "mesh_id": mesh_id,
                **dnm_face(mesh, face_index), "source": source}

    def mesh_logic(self, scene_id, mesh_id, face_index):
        mesh, source = self._mesh(scene_id, mesh_id)
        return {"scope": "offline_dnm_face_logic", "scene_id": scene_id, "mesh_id": mesh_id,
                **dnm_face_logic(mesh, face_index), "source": source}
