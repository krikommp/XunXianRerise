# P0 · resource-loader 跨目录 Python 依赖

[清单](python-inventory.md) 的 **84/84** 个生产文件中，**59** 个直接引用目录外的 **19** 个仓库模块，另 **25** 个没有直接跨目录导入。共 **95** 处，按「源文件 → 模块」去重为 **93** 条边。`read_table` 和 `table_loader` 分别被 49、18 个文件引用，应先明确这两项的读取和错误处理契约。

## 口径与复核

- 基线 `b23545e64f7e87e661ee7b84edee5a3154f66faf`。按清单两类生产行提取文件名，从 Git 读取 `runtime/playerbots-evidence/research/control/world-analysis-plan/resource-loader/` 下对应源码。只用标准库 AST 遍历 `Import` / `ImportFrom`，包括函数体、条件分支及别名，不执行或导入项目代码。按模块根名对照标准库及基线跟踪路径；没有把验证、工具文件作为扫描入口。
- 按导入目标计：标准库 242 处（41 个根名），同目录生产 305 处，同目录验证或工具 13 处，跨目录 95 处，共 655 处。`native_gateway_server.py:843` 动态取标准库 `json`，不计入静态导入。未发现需另装的第三方直接导入。
- 下表 `C/` = `runtime/playerbots-evidence/research/control/`，`P/` = `C/world-analysis-plan/`。源文件相对 `P/resource-loader/`，行号从 1 开始，`*` 表示缩进块内导入。每个外部名称在基线中仅有一个同名模块候选。分类按导入符号的用途，不判定部署状态或 C# 已实现。

## 跨目录目标与直接证据

| 分类 | 目标路径 | 来源数 | 导入符号举例 | 来源与行号 |
|---|---|---:|---|---|
| 表读取 | `P/batch1-table-reader/read_table.py` | 49 | `directory`, `parse_float`, `parse_int` | `world_event_runtime.py:6`、`world_event_schedule.py:6`、`world_event_scripts.py:13`、`gateway_scene.py:9`、`native_gateway_server.py:51`、`first_refresh_dispatch.py:6`、`scene_refresh_objects.py:4`、`gameplay_runtime.py:3`、`resident_scene_service.py:15`、`resident_scene_service.py:164*`、`pixel_script_vm.py:19`、`startup_scripts.py:13`、`interlocution.py:6`、`pet_workshop.py:6`、`travel_resource_index.py:6`、`resource_mount.py:25`、`world_snapshot.py:19`、`scene_areas.py:7`、`scene_catalog.py:9`、`scene_mark_regions.py:6`、`still_door_init.py:3`、`equipment_appearance.py:5`、`equipment_runtime.py:13`、`item_categories.py:7`、`item_use_runtime.py:15`、`starter_inventory.py:12`、`field_practice.py:18`、`fire_skills.py:4`、`mirror_skills.py:5`、`qimen_skills.py:7`、`ranged_skills.py:6`、`ride_skills.py:5`、`ring_skills.py:8`、`scroll_skills.py:5`、`soul_skills.py:7`、`tianjun_skills.py:7`、`training_roster.py:31*`、`warrior_skills.py:5`、`wind_skills.py:6`、`trial_combat.py:37`、`combat_buffs.py:2`、`combat_critical.py:6`、`combat_effects.py:5`、`combat_revival.py:4`、`combat_series.py:6`、`combat_units.py:8`、`field_combat.py:9`、`method_groups.py:7`、`passive_groups.py:7`、`skill_catalog.py:13` |
| 表加载与异常 | `P/batch2-table-loader/table_loader.py` | 18 | `AmbiguousRow`, `Catalog`, `MEMBER_ERRORS` | `world_event_notices.py:5`、`world_event_reload.py:8`、`world_event_schedule.py:7`、`world_event_scripts.py:15`、`scene_refresh_objects.py:7`、`gameplay_runtime.py:4`、`resident_scene_timer.py:7`、`pixel_script_vm.py:20`、`pet_workshop.py:7`、`travel_resource_index.py:10`、`world_data.py:20`、`world_snapshot.py:20`、`scene_areas.py:8`、`scene_catalog.py:11`、`still_door_init.py:4`、`item_categories.py:8`、`method_groups.py:8`、`passive_groups.py:8` |
| 区域与刷新 | `P/area-resource-query/area_query.py` | 7 | `AreaQueryError`, `REFRESH_TEMPLATE_TABLES`, `ResidentArea` | `gateway_scene.py:175*`、`first_refresh_dispatch.py:5`、`resident_scene_service.py:24`、`travel_resource_index.py:5`、`world_snapshot.py:25`、`scene_construction.py:5`、`scene_mark_regions.py:5` |
| 区域关系 | `C/agent-bot/area_relations.py` | 1 | `AreaRelations` | `scene_resources.py:16` |
| 地形高度 | `C/agent-bot/terrain_height.py` | 1 | `TerrainHeight` | `scene_resources.py:18` |
| 空间索引 | `C/agent-bot/recttree_rooted.py` | 1 | `RootedRectTree` | `scene_resources.py:17` |
| 脚本绑定 | `P/binding-results/binding_results.py` | 2 | `BindingResults`, `_integer_cell` | `world_event_scripts.py:12`、`startup_scripts.py:12` |
| 脚本注册 | `P/script-registration/script_registration.py` | 2 | `ScriptRegistration`, `TABLE_ID` | `world_event_scripts.py:14`、`startup_scripts.py:14` |
| 启动配置 | `P/startup-config/startup_config.py` | 2 | `DEFAULT_ENTRY`, `GMS_ENTRY`, `PAYLOAD` | `service_static_inputs.py:8`、`configured_world.py:14` |
| 服务配置 | `C/server-resource-catalog/backend-startup/backend_ini.py` | 1 | `INI_MEMBER`, `load_config` | `service_static_inputs.py:15` |
| 组织结构 | `C/server-resource-catalog/org-schema/org_schema.py` | 1 | `MEMBER`, `load_schema` | `service_static_inputs.py:16` |
| 商人索引 | `C/world-resource-mounts/merchant-startup-query/merchant_startup.py` | 1 | `MerchantStartupIndex` | `world_data.py:25` |
| 天气输入 | `P/area-weather-inputs/area_weather_inputs.py` | 1 | `AreaWeatherInputs` | `world_data.py:152*` |
| 线路协议 | `C/server-minimal/line_protocol.py` | 1 | `line_protocol` | `gateway_line.py:14` |
| 线路服务 | `C/server-minimal/line_server.py` | 1 | `LineServer`, `WhStream` | `gateway_line.py:15` |
| 源码词法 | `C/source_lex.py` | 1 | `mask_comments` | `text_resources.py:22` |
| 资源包读取 | `runtime/dpk_lib.py` | 1 | `Dpk` | `resource_mount.py:24` |
| 编译回调夹具 | `P/compiled-zero-arg-callback/compiled_callback.py` | 1 | `FIXTURE_CASES`, `run_fixture` | `resident_scene_service.py:216*`、`resident_scene_service.py:491*` |
| 合成生命周期夹具 | `P/synthetic-lifecycle/lifecycle_fixture.py` | 1 | `Handle`, `LifecycleError`, `Placement` | `resident_scene_service.py:32` |

## 无直接跨目录导入（不排除间接依赖）

`world_event_state.py`、`gateway_sight.py`、`native_transport.py`、`gateway_lobby.py`、`gateway_scene_script.py`、`gateway_sight_sync.py`、`gateway_world_entry.py`、`rust_position_worker.py`、`service_control_plane.py`、`npc_free_point.py`、`refresh_marker_navigation.py`、`resident_scene_state.py`、`resident_world_clock.py`、`startup_script_dispatch.py`、`interlocution_secondary.py`、`mark_region_query.py`、`scene_door_state.py`、`scene_navigation_bindings.py`、`inventory_runtime.py`、`player_save_codec.py`、`synthetic_actor_checkpoint.py`、`boss_practice.py`、`rust_combat_state.py`、`skill_runtime.py`、`combat_state.py`

## 同目录的非生产依赖（另计）

生产入口也直接引用清单中的 4 个验证模块和 5 个工具模块。不能仅按清单标签删除它们。

| 清单分类 | 同目录目标 | 来源与行号 |
|---|---|---|
| 验证 | `scene_player_entry_fixture.py` | `resident_scene_timer.py:4` |
| 验证 | `scene_timer_state_fixture.py` | `resident_scene_timer.py:5` |
| 验证 | `startup_scene_timer.py` | `resident_scene_timer.py:6` |
| 工具 | `preload_refresh.py` | `resident_scene_service.py:373*`、`world_snapshot.py:185*`、`world_snapshot.py:273*`、`world_snapshot.py:286*`、`scene_navigation_bindings.py:129*` |
| 工具 | `startup_script_dependencies.py` | `resident_scene_service.py:718*` |
| 验证 | `compiled_area_callback.py` | `startup_script_dispatch.py:146*` |
| 工具 | `scene_rectangle_paths.py` | `scene_navigation_bindings.py:7` |
| 工具 | `build_resource_app.py` | `field_practice.py:19` |
| 工具 | `build_ground_effect_client.py` | `field_practice.py:145*` |

## 未决依赖与下一步

1. **静态未定位或多候选：0；运行时解析未验证。** 裸模块名受路径和导入顺序影响。`resource_mount.py:16–25` 按文件存在性插入表读取与 DPK 路径，`world_data.py:13–25` 添加表加载、天气、商人目录；`world_event_schedule.py:6–7` 则直接导入两个表模块。下一步按入口核对路径准备顺序，不把唯一候选当作运行时加载证明。
2. **先核对数据契约。** 从表读取、表加载和资源包开始，补列目录外模块自己的依赖，按固定样本对照数值转换、缺行、重行和缺表行为。此表只覆盖一跳，不含外部模块的传递依赖、原生库、子进程或数据文件。
3. **区分生产行为和夹具。** 追踪 `resident_scene_service.py:32,216,491` 的生命周期及回调路径，再核对上表计时器、预载和构建工具的调用条件。分别记录须迁移的行为与仅用于对照的样本；未核对前不据此认定 P0 全部验收。
