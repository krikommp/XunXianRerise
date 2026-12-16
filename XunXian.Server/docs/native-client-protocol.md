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
