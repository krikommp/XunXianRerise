# 寻仙服务端架构评审与演进方向

基线：2026-12-17 · `c71c4f4` + Batch 5（初始评审基线 `fb2eeae`）· C# 14 / .NET 10

> **评审范围说明**：本文基于对 `XunXian.Server` 源码、`.csproj` 依赖图、命名空间与并发原语的静态检查，以及与 [目标架构设计](server-design.md) 和 [模块与 Python 映射](architecture-map.md) 的对照整理；未执行本轮编译、自动化测试或真实负载压测。

---

## 1. 当前架构概览与正向进展

`XunXian.Server` 初始评审时为 9+1 结构；经 Batch 2A（拆分 `XunXian.CharacterStore`）与 Batch 3（抽离 `XunXian.Protocol`）后，现为 **11 个源码类库/可执行工程 + 1 个测试工程**（下表为 `fb2eeae` 初始基线规模统计）：

| 工程 | 文件数 | 代码行数 | 当前核心职责 |
|---|---|---|---|
| `XunXian.Runtime` | 75 | 7,925 | 在线世界 `OnlineGame`、控制面、离线 `SavedScene`、战斗协调、`Legacy/` |
| `XunXian.Resources` | 52 | 7,111 | DPK 解包、表加载、强类型表模型、导航网格、场景资源快照 |
| `XunXian.Gameplay` | 70 | 6,115 | 属性、技能、战斗公式、背包/装备规则、职业/演武与部分协议类型 |
| `XunXian.Scripting` | 17 | 3,363 | 像素脚本预处理/解析/VM、常驻脚本宿主、热更模块版本管理 |
| `XunXian.Gateway` | 20 | 3,301 | UDP 传输、DH/QuickCrypt、可靠通道、大厅状态机与消息编解码 |
| `XunXian.Persistence` | 13 | 1,159 | v11 存档解析/修改、位置投影、SQLite WAL 存储与操作回执 |
| `XunXian.Events` | 17 | 1,080 | 世界活动日历、调度与动态表重载 |
| `XunXian.Server` | 12 | 801 | 薄 CLI 宿主、`GatewayApplication` 依赖装配与命令行子命令 |
| `XunXian.Core` | 9 | 435 | 数学类型、基础时钟 `WorldClock`、文本编码基础工具 |

### 实际工程依赖 DAG

```text
XunXian.Core
 ├── XunXian.Protocol (仅依赖 Core，纯请求/响应契约)
 ├── XunXian.Persistence
 │    └── XunXian.CharacterStore (独立 CLI 宿主)
 ├── XunXian.Resources
 │    ├── XunXian.Events
 │    └── XunXian.Scripting
 ├── XunXian.Gameplay (依赖 Core, Protocol, Resources, Persistence)
 └── XunXian.Runtime  (依赖 Core, Protocol, Resources, Persistence, Events, Scripting, Gameplay)
      └── XunXian.Gateway (依赖 Core, Protocol, Runtime；无直接 Gameplay 引用)
           └── XunXian.Server (薄 CLI 宿主 exe)
```

**正向基础**：
1. **依赖关系为干净的无环 DAG**：`XunXian.Gateway` 当前仅引用 `Core`、`Gameplay`、`Runtime`，未直接依赖 `Resources` 或 `Persistence`。
2. **协议与状态语义清晰**：原版请求/响应已通过具名 `record` 建模，SQLite 层已具备 WAL 模式、乐观修订号与 `operation_receipt` 幂等回放。
3. **业务正持续向 Runtime 收拢**：近期提交（`e027710`～`fb2eeae`）已将角色目录、大厅进退场、背包换装、世界主循环及私聊查找从 `Gateway` 迁回 `Runtime`（详见 [原版客户端协议与业务调用图](native-client-flow.md) 与 [Gateway 业务迁移验收](gateway-runtime-checks.md)）。

---

## 2. 核心架构问题清单（按影响面排序）

### 2.1 全服单一大锁 `OnlineGame.SyncRoot` 混跑重 CPU、同步磁盘 I/O 与隐性同步发包
目前 UDP 收包循环、200ms 维护重传循环、40ms 世界主循环共用同一把 `game.SyncRoot`：
* **握手密钥计算堵全服**：[NativeGatewayHost.cs](../src/XunXian.Gateway/Server/NativeGatewayHost.cs#L161-L210) 在 `lock (game.SyncRoot)` 内部执行 `NativeTransport.GenerateDhKeyPair()` 与 `DeriveSharedKey()`，新连接握手会阻塞全服数据包处理与世界帧推进。
* **每秒全服同步刷盘堵帧**：[OnlineGame.cs](../src/XunXian.Runtime/Scenes/OnlineGame.cs#L346-L357) 在 `StepFrame` 锁内每秒遍历全部在线玩家调用 `SaveSession(player)` 与 `storage.CheckpointTime()`；而 [SqliteCharacterStore.cs](../src/XunXian.Persistence/SqliteCharacterStore.cs#L55-L68) 每次读写都重新打开数据库连接并执行 `PRAGMA synchronous=FULL` + `BEGIN IMMEDIATE` 同步提交。
* **“锁外发包”存在同步完成漏洞**：[OnlineGameLoop.cs](../src/XunXian.Runtime/Scenes/OnlineGameLoop.cs#L33-L39) 在 `lock (SyncRoot)` 内调用 `publish(results, cancellationToken)`（即 [PublishWorldAsync](../src/XunXian.Gateway/Server/NativeGatewayHost.cs#L389-L395)）。由于 C# `async` 方法在遇到首个真正挂起的 `await` 前会同步执行，UDP `SendAsync` 在内核缓冲未满时通常同步返回，导致整批广播发包实际在锁内执行完毕。

### 2.2 持久化与场景状态双轨并存，且存在全库扫描与高频整包读写
* **在线同时维护两套场景状态**：在线服以 `OnlineGame` + `OfflineControlPlane` 为主路径，但 [OnlinePlayer.cs](../src/XunXian.Runtime/Scenes/OnlinePlayer.cs#L101-L119) 在 `Join` 时仍会通过 [OnlineScenes.cs](../src/XunXian.Runtime/Scenes/OnlineScenes.cs#L9-L18) 挂载 [SavedScene.cs](../src/XunXian.Runtime/Scenes/SavedScene.cs#L19-L33)，同时维护 `.v11` seed 文件与 `world.log`；此外 `XunXian.Runtime/Legacy/` 仍保留旧版 `World`、`Trial`、`Roles` 等实现。
* **背包/装备高频整包读写 v11 Blob**：[OnlineInventory.cs](../src/XunXian.Runtime/Scenes/OnlineInventory.cs#L11-L59) 每次移动物品、切时装或使用道具，都从存储读取完整 v11 字节、解析修改后再整包写回，尚未形成内存权威态 + 脏标记异步落盘。
* **角色列表查询触发全库扫描**：[CharacterDirectory.cs](../src/XunXian.Runtime/ControlPlane/CharacterDirectory.cs#L34-L36) 的 `Owned(ulong account)` 会先枚举 `plane.CharacterKeys()`（全服角色），再逐个 `Read` 并解析整份 v11 存档来过滤归属，绕过了 [SqliteCharacterStore.cs](../src/XunXian.Persistence/SqliteCharacterStore.cs#L117-L126) 已有的 `Characters(account)` 索引查询。

### 2.3 `OnlineGame` 膨胀为上帝对象，缺少 `WorldLine` / `SceneInstance` 分区
* `XunXian.Runtime` 占全库近四分之一代码量，混合了控制面、在线世界、离线场景日志、野外/试炼战斗与 `Legacy/`。
* `OnlineGame` 虽然拆成 5 个 `partial` 文件，仍由单一实例集中持有全服 `online` 字典、断线/退场计时、归属、战斗、任务、组队、模块热更与视野。
* 玩家集合未按 `(SceneId, Line)` 分桶，[OnlineInventory.cs](../src/XunXian.Runtime/Scenes/OnlineInventory.cs#L69-L72) 的外观同步与 [OnlineGame.cs](../src/XunXian.Runtime/Scenes/OnlineGame.cs#L408-L410) 的复活广播均对全服 `Players` 执行 LINQ 过滤，与 [目标架构设计](server-design.md) 中的 `WorldLine` / `SceneInstance` 模型存在差距。

### 2.4 物理工程分层与逻辑命名空间错位
* `Core`、`Events`、`Gameplay`、`Persistence`、`Resources`、`Runtime`、`Server` 共 **7 个工程** 均把大量核心类型放在 `namespace Server` 下，代码层无法通过 `using` 体现层次边界。
* `namespace XunXian.Protocol` 横跨 `XunXian.Gameplay` 与 `XunXian.Runtime` 两个程序集，导致 `XunXian.Gateway` 必须同时引用 `XunXian.Runtime` 与 `XunXian.Gameplay` 才能编解码消息。

### 2.5 Gateway 侧每包热路径分配与隐式状态副作用
* **每包临时分配**：[NativeGatewayHost.cs](../src/XunXian.Gateway/Server/NativeGatewayHost.cs#L261-L333) 每次分发都调用 `Server.Sessions.Values.ToArray()`，[GatewayPacketHandlers.cs](../src/XunXian.Gateway/Handlers/GatewayPacketHandlers.cs#L21-L24) 每次 `Deliver` 都通过 `GroupBy().ToDictionary()` 重建 `OnlinePlayer -> GatewayPeerSession` 映射表（即使 `deliveries` 为空）。
* **投影函数带状态机副作用**：[GatewayPacketHandlers.cs](../src/XunXian.Gateway/Handlers/GatewayPacketHandlers.cs#L29-L37) 在纯出站消息投影方法 `Deliver` 中拦截 `GmsEndGameReply { Ok: true }`，顺带清空 `WorldEpoch`、`SelectedCharacterId` 与 `SelectedLineIndex`，使连接状态清理与消息广播耦合在一起。

### 2.6 装配复杂度、历史收口债与可观测性缺口
* [GatewayApplication.cs](../src/XunXian.Server/GatewayApplication.cs#L19-L82) 硬编码了大量表 ID 魔法数字，并同时兼容 `--dpk`、`--world`、`--world-pack`、`--scenes`、`--character-db` 等多种半重叠启动模式。
* [迁移检查](migration-checks.md) 中记录的 v11 散落读写路径（8 处）尚未完全收拢到 `XunXian.Persistence`；`character-store` 工具入口也仍挂在网关 CLI 下。
* 异常与运行故障主要通过 `Console.Error.WriteLine` 输出，缺少锁等待耗时、帧步进耗时、SQLite 提交延迟与 UDP 重传率等基础可观测指标。

---

## 3. 分阶段演进方向

```mermaid
flowchart LR
    P1["近期：热路径解耦（不改协议）"] --> P2["中期：分区与持久化异步化（双开联调后）"]
    P2 --> P3["远期：单轨真相源与历史清理"]
```

### 近期（高性价比、不改线格式、不阻断原版客户端联调）— 已全部落地
1. **\[已完成 · `9ddd83c`\] 缩小 `OnlineGame.SyncRoot` 临界区**：`FrameHello` 解码、票据校验与 DH 密钥计算已移出锁外；`OnlineGame.RunAsync` 已新增两阶段重载（锁内 `prepare` 入队，锁外 `send` 发 UDP）。
2. **\[已完成 · `9ddd83c`\] 消除 `Owned(account)` 全库扫描**：`OfflineControlPlane` 已透出按账号查询接口，SQLite 模式直接走 `SqliteCharacterStore.Characters(account)`。
3. **\[已完成 · `9ddd83c` / `195a282`\] 清理 Gateway 热路径分配与隐式副作用**：已去掉每包 `ToArray()` 与 `GroupBy().ToDictionary()`；`NativeGatewayHost` 维护 `sessionsByPlayer` $O(1)$ 索引；`Deliver` 改为纯投影，退场清理通过 `ApplyExitTransitions` / `ClearWorldSelection` 显式执行。
4. **\[已完成 · `f71a5f3`\] 收口独立工具入口**：`character-store` 的 `import-v11` / `export-v11` / `backup` 已拆为独立 CLI 工程 `XunXian.CharacterStore`，网关保留 `CharacterStoreBackup.BackupPeriodically`。

### 中期（核心重构）— 主体已落地，剩余项见标注
1. **\[已完成 · `c71c4f4`\] 持久化与 40ms 世界循环解耦**：`SqliteCharacterStore` 复用受管单连接并支持 `SAVEPOINT` 批量提交；`OfflineControlPlane` 引入后台单写者合并队列 `CharacterWriteQueue` 与错峰异步检查点（后续待推进：背包、任务数据表结构化）。
2. **\[已完成主体 · Batch 5\] 按 `(SceneId, Line)` 引入场景分区**：`OnlineGame` 扶正 `World` 所有权，新增 `onlineByAccount` 与 `playersByScene` 分桶；`OnlineWorld` 按 `(Scene, Line)` 维护 NPC 字典与独立 16 位 `AutoId` 池，消除 `SyncSight` 全服 NPC 遍历（后续待推进：`OnlineGameOptions` 构造收拢与进一步拆出 `WorldLine` / `SceneInstance`）。
3. **\[已完成契约抽离 · `737850d` / `a954611`\] 抽离协议契约与统一命名空间**：已独立 `XunXian.Protocol`（按 `Requests/` 与 `Messages/` 业务域组织，零编解码逻辑），移除 `XunXian.Gateway -> XunXian.Gameplay` 直接引用，编解码器归位 `Gateway/Transport/`（后续待推进：新代码禁入 `namespace Server`，老代码随改随迁）。

### 远期（离线 Worker 与历史路径退场后）
1. **消除在线双轨状态**：将在线路径中 `OnlinePlayer` 挂载的 `SavedScene`（`.v11` seed + `world.log`）剥离，确立 SQLite / 内存权威态为单一真相源。
2. **归档/退场 `Legacy/` 与统一 v11 边界**：清理 `XunXian.Runtime/Legacy/`，将剩余散落的 v11 读写全部收拢进 `XunXian.Persistence`。
3. **补齐运行可观测性**：引入结构化日志与基础运行指标（帧耗时、锁竞争、`SafeSender` 窗口积压、SQLite 提交延迟）。

---

## 4. `XunXian.Server/docs/` 现有文档归类索引

| 类别 | 文档 | 定位与状态 |
|---|---|---|
| **架构设计与方向** | [architecture-review.md](architecture-review.md) | **活跃**：当前代码基线架构评审、问题清单与分阶段演进方向（本文） |
| | [server-design.md](server-design.md) | **活跃**：服务端目标架构、职责边界与玩法约定（v1） |
| | [architecture-map.md](architecture-map.md) | **活跃**：9+1 工程依赖图与 Python 84+19 模块全量映射 |
| | [world-rules.md](world-rules.md) | **参考**：区服、线路与地图切换规则 |
| **协议与调用** | [native-client-flow.md](native-client-flow.md) | **活跃**：原版客户端登录至重选人物的协议与业务调用图 |
| | [native-client-protocol.md](native-client-protocol.md) | **活跃**：原版客户端应用消息字节布局与证据清单 |
| **迁移与验收记录** | [migration-checks.md](migration-checks.md) | **活跃**：Python → C# 迁移总台账、待办事项与各阶段实测记录 |
| | [gateway-runtime-checks.md](gateway-runtime-checks.md) | **活跃**：Gateway 业务迁回 Runtime 的专项验收记录 |
| **开发工具与环境** | [local-vm-server.md](local-vm-server.md) | **工具**：本地寻仙 QEMU VM 旧服启动说明 |
| | [scene-worker.md](scene-worker.md) | **工具**：离线 `scene` 进程命令与参数说明 |
| | [wireshark-mcp-test.md](wireshark-mcp-test.md) | **工具**：使用 Codex 分析本地协议抓包的操作手册 |
| **历史基线与阶段快照** | [python-inventory.md](python-inventory.md) | **历史基线**：190 个 Python 文件静态清查清单 |
| | [python-dependencies.md](python-dependencies.md) | **历史基线**：84 个生产文件的跨目录 Python 依赖图 |
| | [parser-roadmap.md](parser-roadmap.md) | **历史规划**：早期 C# 解析与场景开发顺序建议 |
| | [progress.md](progress.md) | **历史记录**：早期离线验证流水记录 |
| | [findings.md](findings.md) | **历史记录**：早期环境与编译器探测笔记 |
| | [task_plan.md](task_plan.md) | **历史记录**：早期迁移任务勾选清单 |
