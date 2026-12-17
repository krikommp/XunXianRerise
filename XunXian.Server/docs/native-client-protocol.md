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
| `71 CB 03` | 7 | 动画编号和逻辑步数各 u16。C# 使用 1／2 结束或取消动作 | Python native_gateway_server.py；真实主表礼盒编码测试，待原版实机验证 |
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
| `70 07` | 3 + 各条目长度之和 | 每条为分线 i32、GBK 短串名称、普通线字段 FF 01 00 00 01，列表以 00 结束。名称取 `--world-lines` 的 `name`，未配置则使用编号加“线” | Python `gateway_lobby.py` 双条目取证、ClientRequestTests、问道 95 创角选线页 |
| `70 04 00` | 12 + v11 载荷 | 保留零、角色 ID u64、CharacterPreview 投影。原版预览过滤记录，名字由 GBK 转 UTF-8，96 项属性快照，省略结束标记 FF；模拟客户端保留原存档 | player_save_codec.py、CharacterPreviewTests、本机 UDP |
| `70 04 01` | 4 或 12 | 结果 u8，0 时追加角色 ID u64，空角色的 ID 为零 | native_transport.py、本机 UDP |
| `70 04 03` | 4 | 创角结果 u8，成功 0、失败 1 | ClientRequestTests、场景 300 双模拟会话 |
| `70 04 04` | 12 | 选角结果 u8、角色 ID i64 | native_transport.py、本机 UDP |
| `70 08` | 3 | 选线成功 1、失败 0 | ClientRequestTests、场景 300 双模拟会话 |
| `70 70` | 10 | 类型 i32 固定 7、事务 i32 | native_transport.py、本机 UDP |
| `70 05` | 12 或 18 | VN2 长度、结果 u8、可选队列 u16 与 FF。保留现有属性头 | native_transport.py、本机 UDP |
| `70 06` | 3 | 返回选角结果 u8，1 表示成功。原版正常重选先收到世界退场通知 | native_transport.py、本机 UDP、问道 95 实机回选角 |
| `C9 02 01` | 11 + 发件人 + 正文 | GB18030 发件人及 u8 长度、VIP i32、零填充、GB18030 正文及 u16 长度，频道 1 | native_transport.py、Phase4dGatewayNetworkTests |

原版用账号各角色的预览先于当前角色查询结果，进图用载荷、按表 22 过滤并排序的属性、场景初始化、玩家出现、追加状态、进图结果的顺序。模拟路径仍用其原有顺序及 v11 存档。载荷在 CharacterPreview 边界构造，外层包长按投影结果计算。2026-12-17 问道 95 连接 C# 服实测从空账号创建两个不同模型和职业的角色，两者分别进入场景 133。重新登录后列表恢复，实测同一连接退场、重选、再次进图。双开以及新手任务和场景交付与旧服的完整对照仍待验收。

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
| `71 C9 01` | 4 | 世界退场通知，末字节为退出方式，重选角色为 1。原版线上为 `70 C9 01 01`，在 `70 06 01` 成功回复前发送 | 旧服 normal-logout-wire-contract、问道 95 回选角、GatewayCharacters 字节断言 |
| `71 CA` | 21 | 保留零、地图、场景和角色对象各 u16、XZ f32、游戏时间 u32 | gateway_world_entry.py、M6EndToEndGatewayTests |
| `71 CB 07` | 6 | 任务 u16、超时时间 u8，删除使用 FF | gateway_world_entry.py、本机 UDP |
| `71 FF 09` | 14 | 种类、两参数及类型标记、公告号 i32、值 i32 | gateway_world_entry.py、M6EndToEndGatewayTests |

旧的 `71 D0` 静物出视野编码在网关无调用者，当前在线场景交付不包含该命令。离线静物、门状态和刷新回归仍由场景测试覆盖。

## 应用路由与客户端请求

应用请求长度为去除两字节路由后的消息长度。除私聊外，下表为客户端至服务端的 Safe 频道 0。频道 0 的路由头为 `66/67` 加路线 u8，1E 为大厅，FF 为当前世界线，00–33 中的其它值只在匹配当前线时分发。频道 1 私聊直接解码。路由优先位只保留在线格式中，现有服务器同等分发两种优先级。大厅单字节请求保留历史尾字节接受范围，定长世界请求按精确长度匹配。

| 层级和命令 | 字节 | 字段及保留项 | 依据及验证 |
| --- | ---: | --- | --- |
| 大厅 `03` | 变长 | 账号 u8 长度 ASCII；VN2 长度和最多 1024 字节 AUTO VData。属性 0 口令、1 验证码、2 八字节扩展、3 角色口令 MD5、4 用户信息、5 版本标记。离线登录只使用账号；扩展语义待证 | native_transport.py、Phase4dGatewayNetworkTests、原版格式模拟 |
| 大厅 `07` | ≥1 | 线路列表请求，无已使用的额外字段 | Phase4cGatewayResidentTests |
| 大厅 `04 01` | ≥2 | 角色信息请求 | native_transport.py、本机 UDP |
| 大厅 `04 03` | 9 + 名称 | GBK 名称 u8 长度且最多 31 字节，职业 u8、模型 u16、保留字 u16、线路 u8。问道 95 实测两组职业与模型，保留字均为 0，语义未知 | native_transport.py、ClientRequestTests、问道 95 两次实际创角 |
| 大厅 `04 04` | 11 + 口令 | 角色 ID i64、ASCII MD5 短串 | native_transport.py、本机 UDP |
| 大厅 `08` | ≥2 | 线路 u8 | ClientRequestTests、双模拟会话 |
| 大厅 `18` | ≥1 | 请求开始游戏 | native_transport.py、本机 UDP |
| 大厅 `05` | 5 | 正事务 i32 | native_transport.py、本机 UDP |
| 世界 `47` | 2 | 移动方式 u8，识别 0–6 | ClientRequestTests |
| 世界 `49` | 3 | 目标 u16 | ClientRequestTests、本机 UDP 战斗 |
| 世界 `4A 00` | 28 | 停步。与下一项共用任务参数、预测标志、位置及导航布局 | native_transport.py、移动测试 |
| 世界 `4A 04` | 28 | 参数 u16、预测字节、三字节未用区、XYZ f32、导航 u64 | native_transport.py、OnlineWorldTests、双 UDP |
| 世界 `4A 07` | 28 | 同任务布局，参数承载尸体对象 u16 | native_transport.py、本机 UDP |
| 世界 `4A 02` | 52 | 技能、目标和任务参数各 u16，随后为瞄准 XYZ 与导航、当前位置 XYZ 与导航、客户端步号 u32。四级回生水样本的技能为 17，目标为本人，偏移 6 的任务参数为背包槽 | native_transport.py、M6EndToEndGatewayTests、2026-12-17 原版客户端 |
| 世界 `29 02` | 9 | 第一个 u16 为领取任务 ID | ClientRequestTests、本机 UDP |
| 世界 `29 06` | 9 | 第一个 u16 为完成任务 ID | ClientRequestTests、本机 UDP |
| 世界 `29 0A` | 9 | 源槽、目标槽、数量各 u16，最后一字节保留。背包拖动和拖到外衣槽样本的数量为 0，表示整组。当前线上运行时按整组移动 | ClientRequestTests、2026-12-17 原版客户端 |
| 世界 `29 0B` | 9 | 物品位置 u16、目标 u16、两个保留字节和参数 u8。原版客户端对礼包、温馨小提示和普通外衣右键均发此包，目标和参数均为零。可右键穿戴的装备由服务端自动选择装备槽 | Python native_gateway_server.py、ClientRequestTests、2026-12-17 原版客户端 |
| 世界 `29 0E` | 9 | 全取已打开尸体，两个 u16 当前未用 | ClientRequestTests、M6EndToEndGatewayTests |
| 世界 `29 1B` | 9 | 传送阵复活，两个 u16 当前未用 | ClientRequestTests、本机 UDP 复活 |
| 世界 `29 23` | 9 | 第一个 u16 为取消的状态序号 | ClientRequestTests、M6EndToEndGatewayTests |
| 世界 `29 2C` | 9 | 时装槽和开关编号各 u16、三个保留字节。原版客户端外衣样本为槽 1816、开关 299，开关两次使用同一请求 | ClientRequestTests、2026-12-17 原版客户端 |
| 世界 `2C 01` | 6 | ping i32 | native_transport.py、双 UDP 回选角 |
| 私聊 `01 01` | 5 + 两个字符串 | GB18030 目标及 u8 长度、GB18030 正文及 u16 长度 | native_transport.py、Phase4dGatewayNetworkTests |

九字节 `29` 命令的末三字节及未被对应子命令使用的参数在解码时跳过。当前没有重发这些入站消息的业务路径。创角保留字和登录扩展在模型内保留原值。

## 世界 UDP 传输帧

长度包括一字节校验和。NativeFrameHeader 解出低四位类型、13 位会话槽与三位频道。可靠 DATA 在 NativeTransport 解出包序号和标志，频道层维护接收顺序、重传窗口、分片以及 VN1/VN2 边界。Safe 频道 0、1 各用独立 QuickCrypt 状态。原版 `81` HELLO 通过首个合法 LOGIN 建立会话。应用服务器之外的 ControlPlaneCodec 保留服务间帧及离线 JSON 命令，生产原版入口使用 NativeAppCodecs。

| 类型和方向 | 字节 | 字段及保留项 | 依据及验证 |
| --- | ---: | --- | --- |
| `01/81` HELLO C→S | 144 | 交换头、128 字节 DH 公钥、客户端 ID 与路由口令各 u32 | native_transport.py、Phase4bTransportRuntimeTests、原版格式模拟 |
| `02` CHALLENGE S→C | 149 | 会话槽 u16、交换标记、三个 u32 定时值、u16 公钥长度、128 字节 DH 公钥 | native_transport.py、Phase4bTransportRuntimeTests |
| `03` REJECT S→C | 8 | 原因 u32，现有世界入口无主动发送调用 | native_transport.py、NativeTransport 控制编码 |
| `04` CLOSE 双向 | 8 | 原因 u32，原版首条应用消息无效时下发原因 2。关连接路径按帧类型处理，未使用客户端原因 | NativeTransport、NativeGatewayHost |
| `05` ACK5 双向 | ≥10 | 频道掩码，各频道含解码和消费序号 u16、VN1 缺失/已到区间、零结束 | native_transport.py、Phase4cGatewayResidentTests、Phase4dGatewayNetworkTests |
| `06` DATA 双向 | ≥8 | 序号 u16、分片低两位、打包 bit 2、载荷；打包由 VN2 长度分隔，明文频道 2、3 禁用分片及打包 | native_transport.py、可靠分片、重传、空闲及重复包专项 |
| `07` NOOP 双向 | 13 | 发送和回显毫秒各 u32、阶段 u8。下行目标槽为客户端 0，上行按服务端会话槽校验 | native_transport.py、双 UDP 保活、旧服完整包、问道 95 选角页停留超过 80 秒 |
| `08 01` PROOF C→S | 23 | 阶段、计数 u16、16 字节证明 | native_transport.py、Phase4bTransportRuntimeTests |
| `08 02` PROOF ACK S→C | 23 | 阶段、计数 u16、16 字节 nonce | native_transport.py、模拟客户端握手 |

## 原版选线 UDP 入口

LocalLineHost 通过 LineProtocol 解码选线消息。Python 依据为 `control/server-minimal/line_protocol.py` 和 `gateway_line.py`，其中版本载荷由原版会话取证。C# 以本机模拟客户端验证选线后连入世界。下列长度包含校验和，标为明文的内部载荷除外。

| 类型和方向 | 字节 | 字段及保留项 | 依据及验证 |
| --- | ---: | --- | --- |
| `01/81` HELLO C→S | ≥135 | 128 字节公钥及 u16 长度，后续扩展当前忽略，测试使用 168 字节 | LineProtocol、Phase4dGatewayNetworkTests |
| `02` 交换 S→C | 149 | 零槽、交换标记、最大客户端数、两个计时值各 u32、公钥长度及公钥 | line_protocol.py 黄金字节、选线专项 |
| `E7` 心跳 C→S/S→C | 13 | 回显原校验和及所有内容 | line_protocol.py、选线回环 |
| `00` 探针 S→C、回复 C→S | 13 | 下行改头为 00 01，保留余下十字节；上行回复仅按低位类型计数 | line_protocol.py、选线回环 |
| `08` 重绑定 S→C | 13 | 类型后保留 11 个零字节，触发客户端证明 | line_protocol.py、选线回环 |
| `08 01` 证明 C→S | 23 | 打包槽与原低位标志、计数 u16、16 字节证明 | line_protocol.py、选线回环 |
| `08 02` 确认 S→C | 23 | 回填槽与低位标志、服务器时间截低 u16、16 字节不透明字段 | line_protocol.py 黄金字节、选线回环 |
| `04/84` 控制 C→S/S→C | 上行 ≥4、下行 8 | 上行只用类型，回复为 84 加六个零字节 | line_protocol.py、选线回环 |
| `86` 数据 S→C | 7 + 密文 | 打包槽、序号 u16、保留零、八字节对齐密文 | line_protocol.py、选线回环 |
| `06/86` 数据 C→S、`85` ACK S→C | 上行 ≥4、ACK 10 | 上行只用类型和打包槽；ACK 回填槽和 01 01 00 01 00 00 | line_protocol.py、选线回环 |
| `5B` 版本 S→C | 72 明文 | 版本长度与 ASCII 版本、34 位置保留 42、40 位置 ASCII 构建号、其它填零 | line_protocol.py 黄金字节、序号 0 解密 |
| `5D` 票据 S→C | 16 明文 | 世界端口 u16、IPv4、路由口令 u32、客户端 ID u32、末字节零 | line_protocol.py 黄金字节、序号 1 解密并连接世界 |

重绑定后的 UDP 源端口变化仍待实机核对。离线资源包缺场景 133，2026-12-17 联调用本地 VM 的场景资源补齐后验证了自动出生与进图。上表只覆盖当前 C# 入口识别或发送的消息，未识别的请求维持原有忽略行为。
