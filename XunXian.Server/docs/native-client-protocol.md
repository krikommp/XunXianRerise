# 原版客户端协议清单

字节数按应用消息自身计算，包含应用前缀，不计 UDP 头、传输帧、可靠分片或 VN2 打包长度。表中的世界命令以内部 `71` 表示，在原版客户端频道 0 单播线上使用 `70`。整数为小端。

## 世界通知与业务结果

以下命令方向均为服务端至客户端。业务先生成具名结果，提交成功后才由网关交付。离线场景仅记录操作和结果，仍使用原有日志格式。

| 命令 | 字节 | 字段及保留项 | 依据及验证 |
| --- | ---: | --- | --- |
| `71 B6` | 8 | 属性 u16、值 i32 | Python 恢复与怒气样本，RecoveryParityTests、RageTests |
| `71 09` | 10 | 属性 i32、值 i32。经验道具兼容消息 | 原 C# ItemUseRuntime 与 Python test_inventory_runtime.py；待原版同屏验证 |
| `71 85 旗标` | 19 | 对象 u16、比例旗标 u8、百分比 u16、尾部 12 字节零。恢复使用 8、9、42，怒气使用 10 | RecoveryParityTests、RageTests、SceneRageTests |
| `71 BF` | 13 | 活跃 u8、组 u16、持续和剩余时间各 u32，清除两时间均为零 | FuryArchiveTests、SkillCooldownTests、本机 UDP 战斗 |
| `71 CC 00` | 127 | InventoryUnit 投影。保留保存项的字节段 [1,4)、[12,21)、[24,136)，这些段同时包含已知属性及未解释的原样字段 | Python starter_inventory.encode_item_add，Phase2aGameplayTests、SceneLootTests |
| `71 CC 01` | 5 | 清空位置 u16 | Python inventory_runtime，InventoryMoveTests |
| `71 CC 02` | 7 | 位置和数量各 u16 | Python inventory_runtime，SavedInventoryTests |
| `71 CC 03` | 7 | 源、目标位置各 u16 | Python inventory_runtime，SavedInventoryTests、EquipmentTests |
| `71 CC 04` | 8 | 模板和数量各 u16、获得原因 u8 | 原 GiftPackets 与 Python 拾取，SceneLootTests |
| `71 CC 05` | 8 | 模板和数量各 u16、消耗原因 u8 | 原 ItemUseRuntime 与 Python 道具消耗；待原版实机验证 |
| `71 CC 06` | 10 | 装备位置 u16、绑定字段标记 5、值 1 和三个零字节 | EquipmentTests 的 Python 首次绑定样本 |
| `71 CC 0B` | 6 | 位置 u16、解锁码 u8，现有路径使用 FF | 原 C# GatewayWorldEntry，待原版实机验证 |
| `71 8D` | 10 | 尸体对象 u16、槽 u8、数量 u24、模板 u16，清除时数量及模板为零 | Python trial_combat.collect，SceneLootTests、本机 UDP 战斗 |
| `71 FF 06` | 23 | 固定公告 1013，四个参数为公告号、GBK「您」、模板 i32、数量 i32 | Python trial_combat.collect，SceneLootTests 顺序及字节断言 |

在线装备与背包处理保留各自原本的回复路径。离线场景的操作结果仍包含叠堆和绑定通知。两条路径的现有行为分别按对应测试验收。

## 大厅回复与私聊投递

下列方向均为服务端至客户端。依据中的 Python 模块位于 `reference/python/runtime/playerbots-evidence/research/control/world-analysis-plan/resource-loader/`。本机 UDP 测试通过 C# 模拟客户端运行，其中包含选择原版 0x81 握手的流程。

| 命令 | 字节 | 字段及保留项 | 依据及验证 |
| --- | ---: | --- | --- |
| `70 03` | 30 | VN2 长度、AUTO 属性 0 结果 u8、1 连接 ID u32、5 账号 ID u64。原版登录成功使用 1，模拟客户端使用 0 | native_transport.py、M6EndToEndGatewayTests |
| `70 07` | 13 + 名称 | 分线 i32、GBK 短串名称，尾部保留 FF 01 00 00 01 00 | 原 GatewayLobby、Phase4cGatewayResidentTests |
| `70 04 00` | 12 + v11 载荷 | 保留零、角色 ID u64、CharacterPreview 投影。原版预览过滤记录，名字由 GBK 转 UTF-8，96 项属性快照，省略结束标记 FF；模拟客户端保留原存档 | player_save_codec.py、CharacterPreviewTests、本机 UDP |
| `70 04 01` | 4 或 12 | 结果 u8，0 时追加角色 ID u64，空角色的 ID 为零 | native_transport.py、本机 UDP |
| `70 04 03` | 4 | 创角结果 u8，成功 0、失败 1 | ClientRequestTests、场景 300 双模拟会话 |
| `70 04 04` | 12 | 选角结果 u8、角色 ID i64 | native_transport.py、本机 UDP |
| `70 08` | 3 | 选线成功 1、失败 0 | ClientRequestTests、场景 300 双模拟会话 |
| `70 70` | 10 | 类型 i32 固定 7、事务 i32 | native_transport.py、本机 UDP |
| `70 05` | 12 或 18 | VN2 长度、结果 u8、可选队列 u16 与 FF。保留现有属性头 | native_transport.py、本机 UDP |
| `70 06` | 3 | 返回选角结果 u8 | native_transport.py、本机 UDP |
| `C9 02 01` | 11 + 发件人 + 正文 | GB18030 发件人及 u8 长度、VIP i32、零填充、GB18030 正文及 u16 长度，频道 1 | native_transport.py、Phase4dGatewayNetworkTests |

原版用预览先于角色查询结果，进图用载荷、按表 22 过滤并排序的属性、场景初始化、玩家出现、追加状态、进图结果的顺序。模拟路径仍用其原有顺序及 v11 存档。载荷在 CharacterPreview 边界构造，外层包长按投影结果计算。原版双开和界面显示仍待实机验收。

## 世界交付

以下方向均为服务端至客户端、频道 0。未赋值字段保留原 C# 编码器的零值，除非表中另述。

| 命令 | 字节 | 字段及保留项 | 依据及验证 |
| --- | ---: | --- | --- |
| `71 80` | 5 | 对象 u16、死亡 1 或出视野 2 | gateway_world_entry.py、OnlineWorldTests、双 UDP 战斗 |
| `71 81` | 29 或 25 | 对象 u16、步行 1 / 停步 8 / 复活 6、XYZ f32、导航 u64，复活形态无速度 | Python 世界及运动代码，OnlineWorldTests、本机 UDP |
| `71 83` | 6 | 对象 u16、朝向 u16 置高位 | 原 GatewayWorldEntry、ClientRequestTests、本机移动 |
| `71 84` | 5 | 对象 u16、移动方式 u8 | ClientRequestTests |
| `71 85 01` | 19 | 对象 u16、战斗标记 1、状态 u16、12 字节零 | gateway_world_entry.py、本机 UDP 战斗 |
| `71 85 0D` | 19 | 对象 u16、复活清除 13、14 字节零 | 原 GatewayWorldEntry、本机 UDP 复活 |
| `71 85 22` | 19 | 对象 u16、出现后追加标记 22、14 字节零 | gateway_world_entry.py、原版格式模拟进图 |
| `71 86` | 6 | 选中者与目标各 u16，目标零表示清除 | 原 GatewayWorldEntry、本机 UDP |
| `71 87` | 15 | 对象 u16、5 字节零、种子 u32、朝向 u16 | gateway_world_entry.py、在线技能 |
| `71 88` | 32 | 对象、技能、目标各 u16、方法 u8、种子 u32、朝向 u16、XZ f32、导航 u64、末字节零 | gateway_world_entry.py、本机 UDP 战斗 |
| `71 89` | 7 | 对象 u16、槽编号左移一位、模型 u16 | 原 GatewayWorldEntry、在线换装 |
| `71 8F` | 9 或 25 | 对象 u16、增删 u8、状态组和序号各 u16；添加含八字节零、时长和提示各 i32 | gateway_world_entry.py、M6EndToEndGatewayTests |
| `71 91` | 9 | 目标 u16、数值 u32、种类 u8 | Python combat、M6EndToEndGatewayTests |
| `71 B4` | 112 | 对象 u16、模型或模板 u16、朝向与玩家位、移动方式 u8、等级 u8、三个 7 位比例、XYZ f32、导航 u64。名称 31 字节加零，玩家携带角色 ID、八槽外观、职业及末字节 100，NPC 使用 GB18030，未解释区保留零 | gateway_world_entry.py、Phase4cGatewayResidentTests、OnlineWorldTests |
| `71 B7 04` | 6 | 任务 u16、状态 u8 | gateway_world_entry.py、本机 UDP |
| `71 B7 05` | 6 | 属性位编号 u16、开关 u8 | 原 GatewayWorldEntry、时装路径 |
| `71 BA 00` | 61 | 拒绝原因 u16、尾部零 | ClientRequestTests 与在线技能 |
| `71 BA 07` | 61 | 尸体对象 u16、尾部零 | 原 GatewayWorldEntry、本机 UDP 拾取 |
| `71 C9` | 9 + v11 载荷 | 保留零、模式 u8、旗标 u8 和值 i32。原版模式 1 转 UTF-8 名称、归并物品快照并省略 FF，模拟模式 0 用原存档 | Python player_save_for_client、CharacterPreviewTests、M6EndToEndGatewayTests |
| `71 CA` | 21 | 保留零、地图、场景和角色对象各 u16、XZ f32、游戏时间 u32 | gateway_world_entry.py、M6EndToEndGatewayTests |
| `71 CB 07` | 6 | 任务 u16、超时时间 u8，删除使用 FF | gateway_world_entry.py、本机 UDP |
| `71 FF 09` | 14 | 种类、两参数及类型标记、公告号 i32、值 i32 | gateway_world_entry.py、M6EndToEndGatewayTests |

旧的 `71 D0` 静物出视野编码在网关无调用者，当前在线场景交付不包含该命令。离线静物、门状态和刷新回归仍由场景测试覆盖。
