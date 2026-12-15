# resource-loader Python 文件与 C# 迁移清单

Git HEAD `b23545e64f7e87e661ee7b84edee5a3154f66faf` 的 `runtime/playerbots-evidence/research/control/world-analysis-plan/resource-loader/` 下共 **190** 个受跟踪的 Python 文件。生产逻辑 **84** 个，其中 **13** 个找到部分对应，**71** 个未确认。另有 **87** 个验证文件和 **19** 个工具文件。没有按整文件判定迁移完成。

按主要职责归入一个域。生产逻辑包括运行时、读取器、服务适配器和练习玩法，分类不代表已部署。验证包括 34 个 `test_`、49 个 `verify_` 和 4 个夹具编译或回放程序。工具包括构建、启动、导出、探查与审计程序。验证与工具单独统计。

仅以同一提交的 `XunXian.Server/src/` 为证据。部分对应表示发现具体行为交集，输入、输出和接入路径仍需验证。未确认表示静态核对未建立对应关系。工作区改动、路线图和测试名称均不计作实现证据。

| 领域 | 生产·部分对应 | 生产·未确认 | 验证 | 工具 | 合计 |
|---|---:|---:|---:|---:|---:|
| 世界活动 | 0 | 6 | 8 | 0 | 14 |
| 网关与视野 | 2 | 8 | 7 | 0 | 17 |
| 服务控制面 | 0 | 2 | 3 | 0 | 5 |
| 刷新与选点 | 0 | 4 | 6 | 2 | 12 |
| 常驻场景与入图 | 4 | 1 | 9 | 0 | 14 |
| 脚本与启动 | 0 | 3 | 6 | 3 | 12 |
| 问答、宠物与旅行 | 0 | 4 | 1 | 0 | 5 |
| 资源与世界数据 | 1 | 4 | 14 | 3 | 22 |
| 场景构建与导航 | 0 | 9 | 17 | 5 | 31 |
| 角色、存档与物品 | 3 | 5 | 5 | 1 | 14 |
| 职业、骑乘与练习 | 0 | 14 | 3 | 3 | 20 |
| 战斗、技能与试炼 | 3 | 11 | 8 | 2 | 24 |
| **合计** | 13 | 71 | 87 | 19 | 190 |

## 世界活动

未确认活动日历、重载、参与状态、脚本和公告索引。

- **生产·未确认**　`world_event_notices.py`、`world_event_reload.py`、`world_event_runtime.py`、`world_event_schedule.py`、`world_event_scripts.py`、`world_event_state.py`
- **验证**　`test_world_event_runtime.py`、`test_world_event_schedule.py`、`test_world_event_state.py`、`verify_resident_event_watch.py`、`verify_world_event_end_index.py`、`verify_world_event_notice_index.py`、`verify_world_event_phase_index.py`、`verify_world_event_reload.py`

## 网关与视野

`Modules/Gateway.cs` 有 `Plain` 和 `SceneText`，`Modules/Sight.cs` 有 `Visibility`。未确认完整网关、进线与视野同步。

- **生产·部分对应**　`gateway_sight.py`、`native_transport.py`
- **生产·未确认**　`gateway_line.py`、`gateway_lobby.py`、`gateway_scene.py`、`gateway_scene_script.py`、`gateway_sight_sync.py`、`gateway_world_entry.py`、`native_gateway_server.py`、`rust_position_worker.py`
- **验证**　`test_gateway_sight.py`、`test_native_gateway_server.py`、`test_native_transport.py`、`verify_field_gateway.py`、`verify_native_gateway.py`、`verify_original_client_entry.py`、`verify_xiaosangcun_gateway.py`

## 服务控制面

未确认外围服务静态输入和控制面状态机。

- **生产·未确认**　`service_control_plane.py`、`service_static_inputs.py`
- **验证**　`test_service_control_plane.py`、`verify_service_control_plane.py`、`verify_service_static_inputs.py`

## 刷新与选点

`Trial.cs` 有试炼怪物状态。未确认通用刷新、首轮分派和选点链路。

- **生产·未确认**　`first_refresh_dispatch.py`、`npc_free_point.py`、`refresh_marker_navigation.py`、`scene_refresh_objects.py`
- **验证**　`test_first_refresh_dispatch.py`、`test_scene_refresh_objects.py`、`verify_refresh_marker_navigation.py`、`verify_refresh_template_audit.py`、`verify_refresh_templates.py`、`verify_scene71_preload_refresh.py`
- **工具**　`preload_refresh.py`、`refresh_template_audit.py`

## 常驻场景与入图

`World.cs` 管理角色与可见范围，`Realtime/Clock.cs` 的 `WorldClock.Advance` 推进 40 ms 步长，`Timers.cs` 有状态写入、入图检查与 `Washi.SubMoney`。未确认全部玩法回调和常驻服务接口。

- **生产·部分对应**　`gameplay_runtime.py`、`resident_scene_state.py`、`resident_scene_timer.py`、`resident_world_clock.py`
- **生产·未确认**　`resident_scene_service.py`
- **验证**　`scene_player_entry_fixture.py`、`scene_timer_state_fixture.py`、`startup_scene_timer.py`、`test_gameplay_runtime.py`、`test_resident_world_clock.py`、`verify_gameplay_runtime.py`、`verify_novice_scene_entry.py`、`verify_resident_area_entry.py`、`verify_xiaosangcun_scene_state.py`

## 脚本与启动

`Timers.cs` 实现了特定回调。未确认通用 PixelScript 执行器、预处理和启动分派。

- **生产·未确认**　`pixel_script_vm.py`、`startup_script_dispatch.py`、`startup_scripts.py`
- **验证**　`compiled_area_callback.py`、`test_pixel_script_vm.py`、`test_startup_scripts.py`、`verify_pixel_script_vm.py`、`verify_script_source_inventory.py`、`verify_startup_script_dependencies.py`
- **工具**　`script_include_plan.py`、`script_source_inventory.py`、`startup_script_dependencies.py`

## 问答、宠物与旅行

未确认问答注册、宠物工坊扫描和旅行资源关联。

- **生产·未确认**　`interlocution.py`、`interlocution_secondary.py`、`pet_workshop.py`、`travel_resource_index.py`
- **验证**　`verify_travel_resource_index.py`

## 资源与世界数据

`Realtime/Table.cs` 的 `KeyIndex` 读取注册表的键和指定字段。完整挂载、脚本文本、世界快照和通用导出仍待核对。

- **生产·部分对应**　`text_resources.py`
- **生产·未确认**　`configured_world.py`、`resource_mount.py`、`world_data.py`、`world_snapshot.py`
- **验证**　`test_resource_mount.py`、`test_table_export.py`、`test_text_resources.py`、`test_world_data.py`、`test_world_snapshot.py`、`verify_basic_resources.py`、`verify_configured_boot.py`、`verify_configured_on_demand.py`、`verify_configured_preload.py`、`verify_configured_resident.py`、`verify_configured_scenes.py`、`verify_relation_audit.py`、`verify_resource_app.py`、`verify_table_export.py`
- **工具**　`build_resource_app.py`、`load_world_resources.py`、`table_export.py`

## 场景构建与导航

`World.cs` 的邻近查询不足以证明场景解码、导航绑定、门或区域判定已迁移。

- **生产·未确认**　`mark_region_query.py`、`scene_areas.py`、`scene_catalog.py`、`scene_construction.py`、`scene_door_state.py`、`scene_mark_regions.py`、`scene_navigation_bindings.py`、`scene_resources.py`、`still_door_init.py`
- **验证**　`test_mark_region_query.py`、`test_scene_catalog.py`、`test_scene_construction.py`、`test_scene_mark_regions.py`、`test_scene_navigation_bindings.py`、`test_scene_rectangle_paths.py`、`test_scene_resources.py`、`test_still_door_init.py`、`verify_mark_region_inventory.py`、`verify_mark_region_query.py`、`verify_mesh_logic_inventory.py`、`verify_navigation_bindings.py`、`verify_preload_construction_audit.py`、`verify_resident_door.py`、`verify_resident_mesh.py`、`verify_scene_input_audit.py`、`verify_scene_resource_report.py`
- **工具**　`mark_region_inventory.py`、`mesh_logic_inventory.py`、`scene_input_audit.py`、`scene_rectangle_paths.py`、`scene_resource_report.py`

## 角色、存档与物品

`Roles.cs` 有背包、装备槽、武器和外观字段及配装命令。未确认完整外观投影、物品使用和首登发放规则。`Journal.cs` 与 `Legacy.cs` 的日志读写和导入不能证明兼容 v11 存档。

- **生产·部分对应**　`equipment_appearance.py`、`equipment_runtime.py`、`inventory_runtime.py`
- **生产·未确认**　`item_categories.py`、`item_use_runtime.py`、`player_save_codec.py`、`starter_inventory.py`、`synthetic_actor_checkpoint.py`
- **验证**　`test_database_schema.py`、`test_inventory_runtime.py`、`test_player_save_codec.py`、`test_synthetic_actor_checkpoint.py`、`verify_database_schema.py`
- **工具**　`database_schema.py`

## 职业、骑乘与练习

`Trial.cs` 的 `TrialSkill` 和通用战斗算法不足以确认各职业连招、骑乘、首领及练习场逻辑。

- **生产·未确认**　`boss_practice.py`、`field_practice.py`、`fire_skills.py`、`mirror_skills.py`、`qimen_skills.py`、`ranged_skills.py`、`ride_skills.py`、`ring_skills.py`、`scroll_skills.py`、`soul_skills.py`、`tianjun_skills.py`、`training_roster.py`、`warrior_skills.py`、`wind_skills.py`
- **验证**　`verify_alpha_slots.py`、`verify_career_combat.py`、`verify_soldier_taunt.py`
- **工具**　`build_practice_icons.py`、`start_field_practice.py`、`switch_career.py`

## 战斗、技能与试炼

`Modules/CombatState.cs` 有序号、目标选择、结算时刻和命中堆算法。`Trial.cs` 有试炼施法、飞行、伤害和任务掉落。未确认完整技能解释、召唤、增益或野外战斗。

- **生产·部分对应**　`rust_combat_state.py`、`skill_runtime.py`、`trial_combat.py`
- **生产·未确认**　`combat_buffs.py`、`combat_critical.py`、`combat_effects.py`、`combat_revival.py`、`combat_series.py`、`combat_state.py`、`combat_units.py`、`field_combat.py`、`method_groups.py`、`passive_groups.py`、`skill_catalog.py`
- **验证**　`test_combat_motion.py`、`test_passive_groups.py`、`test_rust_combat_state.py`、`test_skill_runtime.py`、`verify_companion_combat.py`、`verify_field_combat.py`、`verify_ground_effects.py`、`verify_skill_catalog.py`
- **工具**　`build_ground_effect_client.py`、`probe_ground_pools.py`

## 复核

从仓库根目录执行 `git ls-tree -r --name-only b23545e -- runtime/playerbots-evidence/research/control/world-analysis-plan/resource-loader/`，筛选以 `.py` 结尾的路径并去掉目录前缀。与上文逐项文件名排序比对，190 项全部相同，无遗漏、额外项或重复。仅离线核对源码和计数。
