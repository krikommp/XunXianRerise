# C# 9+1 模块化架构与 Python 全量映射蓝图

本文档定义 `XunXian.Server` 的 9 个服务端项目 + 1 个测试项目的单向依赖结构，并将 [Python 清单](python-inventory.md) 的 84 个生产文件与 [跨目录依赖](python-dependencies.md) 的 19 个模块（共 103 项）逐一映射到目标 C# 项目与子目录。

## 1. 项目分层与依赖 DAG

```
XunXian.Core            (无项目依赖)
 ├── XunXian.Persistence (依赖 Core)
 ├── XunXian.Resources   (依赖 Core)
 │    ├── XunXian.Events    (依赖 Core, Resources)
 │    └── XunXian.Scripting (依赖 Core, Resources)
 ├── XunXian.Gameplay    (依赖 Core, Resources, Persistence)
 └── XunXian.Runtime     (依赖 Core, Resources, Persistence, Events, Scripting, Gameplay)
      └── XunXian.Gateway   (依赖 Core, Resources, Persistence, Gameplay, Runtime)
           └── XunXian.Server (薄 CLI 宿主 exe，依赖全部 8 个类库)
Tests                    (测试 exe，依赖全部 9 个服务端项目)
```

### 架构红线
1. **严格单向依赖**：低层项目禁止引用高层项目，跨层解耦统一通过接口或强类型 DTO 注入。
2. **v11 存档单一真相源**：二进制/Hex/Base64 读写、字段偏移与编码转换集中到 `XunXian.Persistence` 边界，业务层只消费强类型模型（待持续收拢历史散落点）。
3. **表号/列号集中维护**：所有资源表 ID、列索引、DPK/地图/导航格式解析集中到 `XunXian.Resources`。
4. **Legacy 隔离**：`XunXian.Runtime/Legacy/`（原根目录 `World`/`Roles`/`Trial`/`Timers`/`Legacy`/`Replay`/`Realtime`）仅保留既有回归兼容，新增功能不再向其叠加逻辑。

---

## 2. Python 12 大领域 → C# 目标模块全量映射（84 个生产文件）

| 领域 | Python 生产文件 | 目标 C# 项目 / 目录 | 已有对应 / 当前状态 |
|---|---|---|---|
| **世界活动 (6)** | `world_event_notices.py`, `world_event_reload.py`, `world_event_runtime.py`, `world_event_schedule.py`, `world_event_scripts.py`, `world_event_state.py` | `XunXian.Events/` | 已有 `EventNotices`, `WorldEventReload`, `EventRuntime`, `Schedule*`, `EventScripts*`, `EventState`, `ResidentEventWatch`（公告发送与脚本回调执行待接通） |
| **网关与视野 (10)** | `native_transport.py`, `gateway_line.py`, `gateway_lobby.py`, `gateway_scene.py`, `gateway_scene_script.py`, `gateway_world_entry.py`, `gateway_sight.py`, `gateway_sight_sync.py`, `rust_position_worker.py`, `native_gateway_server.py` | `XunXian.Gateway/`（`Transport/`, `Session/`, `Sight/`, `Server/`） | 已有 `XunXian.Core/Modules/Gateway.cs`, `Sight.cs`、`XunXian.Gateway` 契约接口与 `LineProtocol`；完整传输/会话/路由待按拆分方案迁移 |
| **服务控制面 (2)** | `service_control_plane.py`, `service_static_inputs.py` | `XunXian.Runtime/ControlPlane/` | 已迁移 `ServiceStaticInputs`（`xxsrv.ini`、`org-schema.json`、GMS/Gateway 配置）；`service_control_plane` 状态机待迁移 |
| **刷新与选点 (4)** | `first_refresh_dispatch.py`, `npc_free_point.py`, `refresh_marker_navigation.py`, `scene_refresh_objects.py` | `XunXian.Resources/Navigation/` & `XunXian.Runtime/Scenes/` | 已有 `NpcFreePoint`, `RefreshMarkers`, `FirstNpcDispatch`, `SceneRefreshObjects` 等 |
| **常驻场景与入图 (5)** | `gameplay_runtime.py`, `resident_scene_state.py`, `resident_scene_timer.py`, `resident_world_clock.py`, `resident_scene_service.py` | `XunXian.Runtime/Scenes/` & `XunXian.Runtime/Resident/` | 已有 `SavedScene`, `SceneGameplay`, `Clock`；`resident_scene_service` 待完整迁移 |
| **脚本与启动 (3)** | `pixel_script_vm.py`, `startup_scripts.py`, `startup_script_dispatch.py` | `XunXian.Scripting/`（`Registration/`, `Compiler/`, `Startup/`, `Vm/`） | 已迁移 `ScriptRegistration`（表 149）、`PixelScriptPreprocessor`、`PixelScriptLexer`、`StartupScriptDispatcher`；AST 解析与 VM 执行引擎待迁移 |
| **问答、宠物与旅行 (4)** | `interlocution.py`, `interlocution_secondary.py`, `pet_workshop.py`, `travel_resource_index.py` | `XunXian.Gameplay/Social/` & `XunXian.Resources/Travel/` | 已迁移 `InterlocutionStartup`、`InterlocutionInspector`、`PetWorkshopIndex`、`TravelResourceIndex` |
| **资源与世界数据 (5)** | `text_resources.py`, `resource_mount.py`, `world_data.py`, `world_snapshot.py`, `configured_world.py` | `XunXian.Resources/`（`Tables/`, `Text/`, `Mount/`, `World/`） | 已迁移 `TableReader`、`TableLoader`、`TableManager`、`TextResources`、`WorldResources`、`TableSet`、`WorldResourceSnapshot`、`StartupConfigParser`、`ConfiguredWorld` |
| **场景构建与导航 (9)** | `scene_areas.py`, `scene_catalog.py`, `scene_construction.py`, `scene_door_state.py`, `scene_mark_regions.py`, `mark_region_query.py`, `scene_navigation_bindings.py`, `scene_resources.py`, `still_door_init.py` | `XunXian.Resources/Navigation/` & `XunXian.Resources/World/` & `XunXian.Runtime/Scenes/` | 已补齐 `SceneAreaIndex`、`AreaWeatherInputs`、`SceneCatalog`、`AreaRelations`、`MarkRegionQueries` |
| **角色、存档与物品 (8)** | `player_save_codec.py`, `synthetic_actor_checkpoint.py`, `inventory_runtime.py`, `equipment_runtime.py`, `equipment_appearance.py`, `item_categories.py`, `item_use_runtime.py`, `starter_inventory.py` | `XunXian.Persistence/` & `XunXian.Gameplay/`（`Inventory/`, `Equipment/`, `Players/`） | 已补齐 `ItemCategoryIndex`、`StarterInventory`；`ItemUseRuntime` 与 `PixelScriptVM` 待接通 |
| **职业、骑乘与练习 (14)** | `boss_practice.py`, `field_practice.py`, `training_roster.py`, `ride_skills.py`, `fire_skills.py`, `mirror_skills.py`, `qimen_skills.py`, `ranged_skills.py`, `ring_skills.py`, `scroll_skills.py`, `soul_skills.py`, `tianjun_skills.py`, `warrior_skills.py`, `wind_skills.py` | `XunXian.Gameplay/Careers/` & `XunXian.Gameplay/Practice/` | 未迁移 |
| **战斗、技能与试炼 (14)** | `combat_state.py`, `rust_combat_state.py`, `combat_units.py`, `combat_buffs.py`, `combat_critical.py`, `combat_effects.py`, `combat_revival.py`, `combat_series.py`, `skill_catalog.py`, `skill_runtime.py`, `method_groups.py`, `passive_groups.py`, `field_combat.py`, `trial_combat.py` | `XunXian.Gameplay/Combat/` & `XunXian.Gameplay/Skills/` & `XunXian.Runtime/Combat/` | 已补齐 `MethodGroupIndex`、`MethodUnitIndex`、`PassiveGroupIndex`；完整技能目录、Buff/状态效果、战斗单位与野外/试炼 AI 待迁移 |

---

## 3. 19 个跨目录 Python 依赖 → C# 归属映射

| Python 模块 | 归属 C# 项目 | 说明 |
|---|---|---|
| `dpk_lib.py` | `XunXian.Resources` | 已有 `DpkDirectory`, `DpkPackage` |
| `read_table.py`, `table_loader.py` | `XunXian.Resources` | 统一表读取、编码选择与缺表/重行/格式校验契约 |
| `area_query.py`, `area_weather_inputs.py`, `merchant_startup.py` | `XunXian.Resources` | 区域刷新查询、天气输入与商人目录索引 |
| `area_relations.py`, `recttree_rooted.py`, `terrain_height.py` | `XunXian.Resources/Navigation/` | 已有 `NavigationBindings`, `RectangleTree`, `TerrainHeight` |
| `source_lex.py` | `XunXian.Scripting/Lexer/` | 源码词法与注释屏蔽（亦服务于 `text_resources`） |
| `binding_results.py`, `script_registration.py` | `XunXian.Scripting` & `XunXian.Resources` | 脚本绑定结果与脚本注册表 |
| `startup_config.py`, `backend_ini.py`, `org_schema.py` | `XunXian.Runtime/ControlPlane/` | 宿主启动配置、后端 INI 与组织架构静态输入 |
| `line_protocol.py`, `line_server.py` | `XunXian.Gateway/Transport/` | 线路协议帧与线路服务端抽象 |
| `compiled_callback.py`, `lifecycle_fixture.py` | `Tests/`（夹具） | 仅用于对照验证的夹具，不进入服务端生产程序集 |

---

## 4. 超大 Python 文件拆分规则（禁止单文件平铺翻译）

| Python 原文件 (行数) | C# 目标拆分单元 |
|---|---|
| `native_gateway_server.py` (9,550) | 拆入 `XunXian.Gateway/`：`Transport/`（编解码与通道）、`Session/`（登录/大厅/进线状态机）、`Sight/`（视野与移动广播）、`Handlers/`（按业务域拆分的包处理器）、`Server/`（调度主循环与路由表） |
| `skill_catalog.py` (2,668) | 拆入 `XunXian.Gameplay/Skills/`：静态技能定义模型、表解析加载器、触发/伤害/消耗解析器 |
| `pixel_script_vm.py` (2,605) | 拆入 `XunXian.Scripting/`：`Compiler/`（词法与指令解码）、`Vm/`（栈帧/寄存器/执行状态）、`Host/`（宿主函数注册与回调表） |
| `field_combat.py` (2,477) | 拆入 `XunXian.Gameplay/Combat/` 与 `XunXian.Runtime/Combat/`：单位威胁/仇恨表、AI 状态机、掉落归属结算、野外战斗驱动 |
| `trial_combat.py` (2,164) | 拆入 `XunXian.Gameplay/Combat/` 与 `XunXian.Runtime/Combat/`：试炼施法校验、飞行弹道、阶段结算、拾取与奖励发放 |

---

## 5. 不依赖外部资源包的后续移植分期

1. **Phase 1 — 资源、表格与世界装配层**：补齐 `read_table` / `table_loader` 契约、`text_resources`、`resource_mount`、`world_data`、`world_snapshot`、`configured_world`、`scene_areas`、`mark_region_query`（均用合成测试样本做单元对照）。
2. **Phase 2 — 战斗、技能与全职业闭环**：`skill_catalog`、`skill_runtime`、`combat_state`、`combat_units`、`combat_buffs`、`combat_effects`、`method_groups`、`passive_groups`、`field_combat`、`trial_combat` 及 14 个职业/骑乘/练习模块。
3. **Phase 3 — 脚本 VM、外围玩法与物品使用**：`pixel_script_vm`、`startup_scripts`、`startup_script_dispatch`、`item_categories`、`item_use_runtime`、`starter_inventory`、`interlocution*`、`pet_workshop`、`travel_resource_index`。
4. **Phase 4 — 控制面、常驻服务与原生网关**：`service_static_inputs`、`service_control_plane`、`resident_scene_service`、`native_transport`、`line_protocol`、`line_server`、`gateway_*`、`native_gateway_server`。

---

## 6. 全量结构化移植完成清单（纯源码模式验证）

- **Phase 1 (`XunXian.Resources`)**：`SourceLexer`、`TableReader`、`TableLoader`、`TextResources`、`WorldResources`、`SceneAreaIndex`、`AreaWeatherInputs`、`MerchantStartupIndex`、`TableSet`、`StartupConfig`、`ConfiguredWorld`、`MarkRegionQueries`、`AreaRelations`、`SceneCatalog`、`TravelResourceIndex`（Tests: `Phase1aResourceTests`、`Phase1bWorldResourceTests`、`Phase1cNavigationTravelTests`）。
- **Phase 2 (`XunXian.Gameplay` & `XunXian.Runtime/Combat`)**：`ItemCategoryIndex`、`StarterInventory`、`PetWorkshopIndex`、`Interlocution`、`MethodGroupIndex`、`PassiveGroupIndex`、`SkillRuntime`、`SkillCatalogModels`、`SkillCatalog`、`CombatEffects`、`CombatBuffs`、`CombatUnits`、`CombatStateModels`、`RustCombatState`、`FieldCombat`、`TrialCombat`，以及 14 个职业/演武模块（`BossPractice`、`FieldPractice`、`TrainingRoster`、`RideSkills`、`FireSkills`、`MirrorSkills`、`QimenSkills`、`RangedSkills`、`RingSkills`、`ScrollSkills`、`SoulSkills`、`TianjunSkills`、`WarriorSkills`、`WindSkills`）（Tests: `Phase2aGameplayTests`、`Phase2bCombatCoreTests`、`Phase2cCombatEngineTests`、`Phase2dCareerPracticeTests`）。
- **Phase 3 (`XunXian.Scripting` & `XunXian.Runtime/Inventory`)**：`ScriptRegistration`、`PixelScriptLexer`、`PixelScriptPreprocessor`、`PixelScriptAst`、`PixelScriptParser`、`PixelScriptVm`、`WorldScriptHost`、`StartupScriptRequests`、`ItemUseRuntime`（Tests: `Phase3aScriptingTests`、`Phase3bPixelScriptVmTests`、`Phase2bCombatCoreTests`）。
- **Phase 4 (`XunXian.Runtime` & `XunXian.Gateway` & `XunXian.Server`)**：`ServiceStaticInputs`、`ControlPlaneProtocol`、`ResidentSceneState`、`ResidentSceneTimer`、`ResidentSceneService`、`GameplayRuntime`、`PositionWorker`、`LineProtocol`、`NativeTransport`、`NativeTransportChannels`、`NativeAppCodecs`、`GatewaySight`、`GatewaySightSync`、`GatewayLobby`、`GatewayWorldEntry`、`GatewayLine`、`GatewayScene`、`GatewaySceneScript`、`GatewayPeerSession`、`GatewayPacketHandlers`（已拆分为 `LobbyPacketHandler`、`WorldMovementHandler`、`CombatPacketHandler`、`InventoryQuestHandler`、`SocialPacketHandler`）、`NativeGatewayServer`、`NativeGatewayHost`、`NativeGatewayClient`、`GatewayRunner`（Tests: `Phase4aGatewayControlTests`、`Phase4bTransportRuntimeTests`、`Phase4cGatewayResidentTests`、`Phase4dGatewayNetworkTests`、`M5ResidentServiceTests`、`M6EndToEndGatewayTests`）。
- **M1–M6 强类型表收拢与等价补实**：`XunXian.Resources/Tables/TypedTables.cs` 统一收拢高频表与列索引（含 `ItemTableRow`、`ItemUseTableRow`、`AnimationTableRow`、`LevelTableRow`、`ScriptRegistryRow`、`DropTableRow`、`StateTraitRow`、`StateDataRow`、`StateGroupRow`、`StateBindingRow`、`MethodUnitRow`、`RideLinkRow`、`RideTableRow`、`CareerTableRow`、`BoxTableRow`、`ModelTableRow`）；M1–M6 均已在真实 DPK/恢复包全量回归（320/320）与仓库外无 Python 独立构建运行（309 passed, 0 failed, 11 skipped）验证通过。
