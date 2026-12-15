"""Build resident data tables, named refresh sets and script sources from a mounted world."""

import sys
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property, lru_cache
from pathlib import Path
from types import MappingProxyType

from resource_mount import WorldResources, describe_member
from text_resources import as_refresh, load_script, load_tsv

TABLE_LOADER = Path(__file__).resolve().parent.parent / "batch2-table-loader"
WEATHER_INPUTS = TABLE_LOADER.with_name("area-weather-inputs")
MERCHANT_QUERY = TABLE_LOADER.parents[1] / "world-resource-mounts/merchant-startup-query"
if Path(__file__).is_file():
    for folder in (TABLE_LOADER, WEATHER_INPUTS, MERCHANT_QUERY):
        if folder.is_dir():
            sys.path.insert(0, str(folder))
from table_loader import MEMBER_ERRORS, Catalog, TableManager, load_table
from item_categories import ITEM_TABLE, ItemCategoryIndex
from method_groups import METHOD_GROUP_INPUTS, METHOD_UNIT_INPUTS, MethodGroupIndex, MethodUnitIndex
from pet_workshop import PET_WORKSHOP_TABLE, PetWorkshopIndex
from passive_groups import PassiveGroupIndex
from merchant_startup import MerchantStartupIndex
from scene_areas import AREA_TABLE, SCENE_TABLE, SceneAreaIndex


def named_refresh_paths(resources):
    return (path for path in resources.names("mb")
            if path.startswith(("server/area_refresh/", "server/still_refresh/")))


def read_named_refresh(resources, path):
    member = resources.read("mb", path)
    table = load_tsv(member.data)
    return member, table, as_refresh(path, table)


def load_script_sources(resources):
    scripts, sources, errors = {}, {}, {}
    for path in resources.names("script"):
        if not path.lower().endswith((".c", ".h")):
            continue
        try:
            member = resources.read("script", path)
            scripts[path] = load_script(path, member.data)
            sources[path] = {**describe_member(member), "root_block": getattr(member, "root_block", None)}
        except (ValueError, OSError) as exc:
            errors["script/" + path] = str(exc)
    return scripts, sources, errors


@dataclass
class TableSet:
    manager: TableManager
    skipped: dict
    errors: dict
    missing_members: dict

    @classmethod
    def load(cls, resources, namespace, ids=None):
        @lru_cache(maxsize=None)
        def read(path):
            return resources.read(namespace, path)

        try:
            catalog = Catalog.read(read)
        except MEMBER_ERRORS as exc:
            empty = MappingProxyType({})
            return cls(TableManager(empty, empty), {}, {"index_list.txt": str(exc)}, {})
        return cls.load_from_catalog(catalog, read, ids)

    @classmethod
    def load_from_catalog(cls, catalog, read, ids=None, *, source_records=None):
        selection = catalog.registrations if ids is None else dict.fromkeys(ids)
        loaded, skipped, errors, missing = {}, {}, {}, {}
        for table_id in selection:
            registration = catalog.registrations.get(table_id)
            if registration is None:
                errors[table_id] = "unregistered"
                continue
            try:
                if registration.side not in (0, 1):
                    skipped[table_id] = registration.side
                else:
                    absent = []
                    loaded[table_id] = load_table(registration, read, missing_members=absent,
                                                  source_records=source_records)
                    if absent:
                        missing[table_id] = absent
            except MEMBER_ERRORS as exc:
                errors[table_id] = str(exc)
        manager = TableManager(MappingProxyType(catalog.index), MappingProxyType(loaded))
        return cls(manager, skipped, errors, missing)

    def summary(self):
        return {"registered": len(self.manager.tables),
                "loaded_from_files": sum(bool(table.members) for table in self.manager.tables.values()),
                "missing_members": self.missing_members, "skipped_by_side": dict(Counter(self.skipped.values())),
                "errors": self.errors}

    def table_info(self, table_id):
        """Describe a table's registration and the members available in this snapshot."""
        result = {"table_id": table_id, "index": dict(self.manager.index)}
        if "index_list.txt" in self.errors:
            return {**result, "status": "index_error", "detail": self.errors["index_list.txt"]}
        if table_id in self.skipped:
            return {**result, "status": "filtered_side", "side": self.skipped[table_id]}
        if table_id in self.errors:
            detail = self.errors[table_id]
            return {**result, "status": "unregistered" if detail == "unregistered" else "load_error",
                    "detail": detail}
        table = self.manager.tables.get(table_id)
        if table is None:
            return {**result, "status": "not_selected"}
        registration = table.registration
        missing = self.missing_members.get(table_id, ())
        if missing:
            status = "partial" if table.members else "missing_members"
        else:
            status = "loaded" if table.records else "empty"
        return {**result, "status": status, "registration": {"index_line": registration.line,
                "side": registration.side, "key_column": registration.key_column,
                "first_record": registration.first_record, "requested_members": registration.paths,
                "column_types": table.column_types}, "members": table.members, "missing_members": missing,
                "records": len(table.records), "indexed_keys": len(table.by_key),
                "ambiguous_keys": len(table.ambiguous), "invalid_keys": table.invalid_keys}


@dataclass
class WorldData:
    main: TableSet
    dynamic: TableSet
    refresh: dict
    other_named: dict
    scripts: dict
    unresolved_includes: list
    errors: dict
    refresh_sources: dict = field(default_factory=dict)
    item_categories: ItemCategoryIndex | None = None
    scene_areas: SceneAreaIndex | None = None
    method_groups: MethodGroupIndex | None = None
    method_units: MethodUnitIndex | None = None
    pet_workshop: PetWorkshopIndex | None = None
    script_sources: dict = field(default_factory=dict)
    named_refresh_sources: dict = field(default_factory=dict)
    script_paths: tuple = ()

    @cached_property
    def area_weather(self):
        from area_weather_inputs import AreaWeatherInputs
        return AreaWeatherInputs.from_world(self)

    @cached_property
    def passive_groups(self):
        return PassiveGroupIndex.from_tables(self.main.manager.tables, self.main.missing_members)

    @cached_property
    def merchants(self):
        return MerchantStartupIndex.from_tables(self.main.manager.tables, self.main.missing_members)

    @classmethod
    def load(cls, resources, main_ids=None, dynamic_ids=None):
        """Loaded records and script text remain accessible after closing the mount."""
        main = TableSet.load(resources, "mb", main_ids)
        items = main.manager.tables.get(ITEM_TABLE)
        category_index = (ItemCategoryIndex.from_table(items, main.missing_members.get(ITEM_TABLE, ()))
                          if items is not None else None)
        scenes, areas = (main.manager.tables.get(key) for key in (SCENE_TABLE, AREA_TABLE))
        scene_areas = None
        if scenes is not None and areas is not None:
            missing = [path for key in (SCENE_TABLE, AREA_TABLE) for path in main.missing_members.get(key, ())]
            scene_areas = SceneAreaIndex.from_tables(scenes, areas, missing)
        method_units = None
        if any(key in main.manager.tables for key in METHOD_UNIT_INPUTS):
            method_units = MethodUnitIndex.from_tables(main.manager.tables, main.missing_members)
        method_groups = None
        if any(key in main.manager.tables for key in METHOD_GROUP_INPUTS):
            method_groups = MethodGroupIndex.from_tables(main.manager.tables, main.missing_members, unit_index=method_units)
        workshop_table = main.manager.tables.get(PET_WORKSHOP_TABLE)
        pet_workshop = (PetWorkshopIndex.from_table(workshop_table, main.missing_members.get(PET_WORKSHOP_TABLE, ()))
                        if workshop_table is not None else None)
        dynamic = TableSet.load(resources, "dynamicmb", dynamic_ids)
        refresh, other_named, errors, refresh_sources = {}, {}, {}, {}
        named_refresh_sources = {}
        for path in named_refresh_paths(resources):
            try:
                member, table, named = read_named_refresh(resources, path)
                source = describe_member(member)
                named_refresh_sources[path] = {**source, "root_block": getattr(member, "root_block", None)}
                if named is None:
                    other_named[path] = table
                else:
                    refresh[path] = named
                    refresh_sources["mb", path] = source
            except (ValueError, OSError) as exc:
                errors["mb/" + path] = str(exc)
        scripts, script_sources, script_errors = load_script_sources(resources)
        errors.update(script_errors)
        unresolved = [
            {"source": path, "line": include.line, "operand": include.operand}
            for path, script in scripts.items() for include in script.includes
            if include.candidate not in scripts
        ]
        return cls(main, dynamic, refresh, other_named, scripts, unresolved, errors, refresh_sources,
                   category_index, scene_areas, method_groups, method_units, pet_workshop, script_sources,
                   named_refresh_sources=named_refresh_sources, script_paths=tuple(resources.names("script")))

    def summary(self):
        return {
            "main_tables": self.main.summary(), "dynamic_tables": self.dynamic.summary(),
            "named_refresh_files": dict(Counter(table.kind for table in self.refresh.values())),
            "other_named_files": sorted(self.other_named), "script_sources_and_headers": len(self.scripts),
            "direct_include_sites": sum(len(unit.includes) for unit in self.scripts.values()),
            "unresolved_includes": self.unresolved_includes, "resource_errors": self.errors,
        }


def load_scene(resources: WorldResources, path, *, sources=None):
    """Read one scene member on demand, retaining its parsed data for the caller."""
    from scene_resources import load_scene_resource
    member = resources.read("scn", path)
    decoded = load_scene_resource(path, member.data)
    if sources is not None:
        sources["scn", path] = describe_member(member)
    return decoded
