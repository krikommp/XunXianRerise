"""Package the world resource CLI as a reproducible, source-only Python zipapp."""

import argparse
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile, ZipInfo


HERE = Path(__file__).resolve().parent
PLAN = HERE.parent
CONTROL = PLAN.parent
RUNTIME = CONTROL.parents[2]
SOURCES = (
    HERE / "load_world_resources.py", HERE / "world_snapshot.py", HERE / "world_data.py", HERE / "table_export.py",
    HERE / "resident_scene_service.py", HERE / "resident_world_clock.py", HERE / "resident_scene_timer.py",
    HERE / "refresh_template_audit.py", HERE / "first_refresh_dispatch.py",
    HERE / "refresh_marker_navigation.py", HERE / "npc_free_point.py",
    HERE / "preload_refresh.py",
    HERE / "startup_scripts.py", HERE / "startup_script_dispatch.py", HERE / "compiled_area_callback.py",
    HERE / "startup_script_dependencies.py",
    HERE / "script_source_inventory.py",
    HERE / "script_include_plan.py",
    HERE / "startup_scene_timer.py", HERE / "scene_timer_state_fixture.py", HERE / "scene_player_entry_fixture.py",
    HERE / "world_event_scripts.py", HERE / "world_event_schedule.py", HERE / "world_event_state.py",
    HERE / "world_event_notices.py",
    HERE / "travel_resource_index.py",
    HERE / "world_event_reload.py", HERE / "world_event_runtime.py",
    PLAN / "compiled-zero-arg-callback/compiled_callback.py",
    HERE / "gameplay_runtime.py", HERE / "pixel_script_vm.py",
    HERE / "player_save_codec.py", HERE / "service_control_plane.py", HERE / "native_transport.py",
    HERE / "native_gateway_server.py", HERE / "gateway_scene.py", HERE / "gateway_scene_script.py",
    HERE / "gateway_sight.py", HERE / "gateway_sight_sync.py", HERE / "combat_state.py",
    HERE / "rust_position_worker.py", HERE / "rust_combat_state.py",
    HERE / "gateway_line.py", HERE / "gateway_lobby.py",
    HERE / "gateway_world_entry.py", HERE / "starter_inventory.py", HERE / "inventory_runtime.py",
    HERE / "equipment_appearance.py", HERE / "equipment_runtime.py", HERE / "item_use_runtime.py",
    HERE / "trial_combat.py", HERE / "combat_units.py", HERE / "warrior_skills.py",
    HERE / "soul_skills.py", HERE / "tianjun_skills.py", HERE / "mirror_skills.py", HERE / "wind_skills.py", HERE / "scroll_skills.py", HERE / "fire_skills.py", HERE / "combat_buffs.py", HERE / "ring_skills.py", HERE / "combat_critical.py", HERE / "combat_effects.py", HERE / "qimen_skills.py", HERE / "ranged_skills.py", HERE / "combat_series.py",
    HERE / "combat_revival.py", HERE / "skill_runtime.py", HERE / "skill_catalog.py", HERE / "ride_skills.py",
    HERE / "field_combat.py", HERE / "training_roster.py", HERE / "boss_practice.py",
    HERE / "resident_scene_state.py",
    CONTROL / "server-minimal/line_protocol.py", CONTROL / "server-minimal/line_server.py",
    HERE / "synthetic_actor_checkpoint.py",
    PLAN / "synthetic-lifecycle/lifecycle_fixture.py",
    HERE / "scene_catalog.py", HERE / "scene_resources.py", HERE / "scene_resource_report.py",
    HERE / "scene_navigation_bindings.py", HERE / "scene_rectangle_paths.py", HERE / "text_resources.py",
    HERE / "resource_mount.py", HERE / "item_categories.py", PLAN / "area-resource-query/area_query.py",
    HERE / "scene_areas.py", HERE / "scene_mark_regions.py", HERE / "mark_region_inventory.py", HERE / "mark_region_query.py",
    HERE / "scene_input_audit.py", HERE / "mesh_logic_inventory.py", HERE / "service_static_inputs.py",
    HERE / "scene_door_state.py", HERE / "still_door_init.py", HERE / "scene_refresh_objects.py", HERE / "scene_construction.py",
    HERE / "database_schema.py",
    CONTROL / "server-resource-catalog/backend-startup/backend_ini.py",
    CONTROL / "server-resource-catalog/org-schema/org_schema.py",
    HERE / "method_groups.py", HERE / "pet_workshop.py", HERE / "interlocution.py",
    HERE / "interlocution_secondary.py",
    PLAN / "area-weather-inputs/area_weather_inputs.py",
    HERE / "passive_groups.py",
    CONTROL / "world-resource-mounts/merchant-startup-query/merchant_startup.py",
    PLAN / "area-entry-registration/area_entry.py", PLAN / "binding-results/binding_results.py",
    PLAN / "script-registration/script_registration.py", PLAN / "header-index/header_symbols.py",
    PLAN / "batch2-table-loader/table_loader.py", PLAN / "batch1-table-reader/read_table.py",
    CONTROL / "source_lex.py", CONTROL / "agent-bot/area_relations.py",
    CONTROL / "agent-bot/recttree_rooted.py", CONTROL / "agent-bot/terrain_height.py",
    RUNTIME / "dpk_lib.py", HERE / "configured_world.py", PLAN / "startup-config/startup_config.py",
)


def build(output):
    target = Path(output).resolve()
    if target.suffix.lower() != ".pyz":
        raise ValueError("choose an output file with the .pyz suffix")
    entries = {path.name: path.read_bytes() for path in SOURCES}
    if len(entries) != len(SOURCES):
        raise ValueError("duplicate runtime module name")
    entries["__main__.py"] = b"from load_world_resources import run_cli\n\nrun_cli()\n"
    with NamedTemporaryFile(dir=target.parent, prefix=".resource-app-", delete=False) as stream:
        temporary = Path(stream.name)
    try:
        with ZipFile(temporary, "w") as app:
            for name, content in sorted(entries.items()):
                # Explicit metadata keeps output independent of checkout mtimes and host OS.
                member = ZipInfo(name)
                member.create_system = 3
                member.external_attr = 0o100644 << 16
                app.writestr(member, content)
        digest = hashlib.sha256(temporary.read_bytes()).hexdigest()
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(build(args.output), args.output)
