# 寻仙服务端目标架构与玩法约定

设计稿 v1 · 2026-12-16 · 代码基线 `1f0d288` · C# 14 / .NET 10

**目标是单机小服、多阵营多线路，在线世界可以脱离 Gateway 独立运行。** 玩家请求、怪物 AI、离线测试和未来的管理工具调用同一套游戏规则。第一批交付以两名玩家进入同一地图、观察同一只怪物并完成战斗、拾取、重连为准。

| 标记 | 如何使用 |
|---|---|
| 已确认 | 本轮讨论确定的产品行为。自行设计的玩法单独标注，不据此推断原版实现 |
| 方案 | 建议的职责、类名、表结构及迁移步骤。优先复用已有类型，按业务流程逐步落地 |
| 待核对 | 缺少资源、协议或实机证据。允许保留未知值，不能将猜测写成固定规则 |
| 现状 | 对基线代码及历史验收记录的描述。下文类图均为目标设计 |

**阅读顺序**　[运行边界](#1-运行边界) · [世界与角色归属](#2-世界与角色归属) · [实体与战斗](#3-实体与战斗) · [存档](#4-存档与恢复) · [配置与脚本](#5-配置与脚本) · [交付计划](#6-交付计划) · [待核对](#7-待核对)

## 1 运行边界

### 现状与目标

[GatewayPeerSession](../src/XunXian.Gateway/Session/GatewayPeerSession.cs) 继承在线玩家并持有施法、自动接近、飞行物等状态。[NativeGatewayHost](../src/XunXian.Gateway/Server/NativeGatewayHost.cs) 维护循环还参与推进世界。[OnlineWorld](../src/XunXian.Runtime/Scenes/OnlineWorld.cs) 已管理 NPC、视野和刷新。[SavedScene](../src/XunXian.Runtime/Scenes/SavedScene.cs) 和离线 Worker 有自己的成员和日志路径。已有离线测试不能单独证明在线逻辑能脱离网络运行。

**方案**　单进程启动。先让同一世界内的变更按确定顺序执行，不提前分布式化。下图实线表示主要调用，虚线表示结果交付。Server 装配依赖，Runtime 不引用 Gateway。

```mermaid
flowchart LR
    Client[当前版本客户端] --> Gateway[Gateway 连接与协议]
    Gateway --> API[游戏服务接口]
    Test[无网络测试驱动] --> API
    Admin[管理接口预留] --> API
    API --> Runtime[Runtime 在线世界]
    Runtime --> Gameplay[Gameplay 玩法规则]
    Runtime --> Store[Persistence 存档与事务]
    Runtime --> Config[Resources 配置快照]
    Gameplay --> Config
    Runtime --> Scripts[Scripting 脚本宿主]
    Runtime -.领域结果与接收范围.-> Gateway
    Gateway -.原版消息.-> Client
```

| 责任方 | 唯一管理的内容 | 边界 |
|---|---|---|
| Core | 标识、数学类型、时钟基础能力 | 无具体玩法及网络依赖 |
| Server | 启动参数、装配、关服顺序 | 不注册测试角色、固定技能、测试哨兵或兜底奖励 |
| Gateway | 连接、选线协议、收发、可靠性、会话与角色映射 | 解析一次，按类型提交命令。发送时按目标客户端编码，不直接改血量或存档 |
| Runtime | 在线角色、实例、世界步进、迁移和操作提交顺序 | 每个实体只有一个可写状态。按场景确定可见范围 |
| Gameplay | 属性、技能、战斗、AI、掉落、任务规则 | 使用强类型输入，返回变更与结果。逐步移出直接存档读写 |
| Resources | 资源来源、版本、解析、定义查询 | 原表列、编码和特殊字符串留在解析层 |
| Persistence | SQLite 事务、恢复、原版存档转换 | 不决定经验、掉落和任务条件 |
| Scripting / Events | 脚本版本、事件规则与调度接口 | 运行状态由 Runtime 持有，事件进度按线路隔离 |

现有项目关系见 [模块与 Python 映射](architecture-map.md)。图中的服务接口是进程内契约。未来 GM 后台只预留鉴权、授权、操作审计和业务命令入口，不开放任意 SQL 或脚本执行。

### 会话与世界步进

```mermaid
classDiagram
    class GatewaySession {
        ConnectionId connection
        SessionEpoch epoch
        CharacterId character
    }
    class IGameService {
        <<interface>>
        +Submit(command)
        +Reconnect(identity)
    }
    class WorldRuntime {
        +Step(gameTick)
        +DrainResults()
    }
    class PlayerRegistry {
        +Attach(account, character)
        +Resume(account, epoch)
        +Expire(gameTick)
    }
    GatewaySession --> IGameService : 提交请求
    WorldRuntime ..|> IGameService
    WorldRuntime *-- WorldClock
    WorldRuntime *-- PlayerRegistry
    PlayerRegistry "1" o-- "0..*" Player : 在线索引
    WorldRuntime *-- "1..*" WorldLine
    WorldLine *-- LineEventState
    WorldLine *-- "0..*" SceneInstance
    SceneInstance *-- EntityManager
    SceneInstance *-- VisibilitySystem
    SceneInstance *-- SpawnSystem
    EntityManager --> Player : 引用同一实例
```

**方案**　沿用 [WorldClock](../src/XunXian.Core/Clock.cs) 的 40 ms 基准步长。由 Runtime 接受输入、推进移动、处理到期事件与战斗、提交结果、更新视野。固定同帧事件顺序，记录世界帧和事件序号。客户端位置报告只校验同一份运动结果，不能额外消费一次移动帧。网络重传和超时使用独立的单调时钟。某条连接积压时单独重同步或断开，其他连接仍能收到同批通知。

## 2 世界与角色归属

### 阵营、线路和地图

**已确认**　当前玩法有两个阵营，每个阵营有多条线路。数量、名称、地图和传送关系取配置。所有线路共享游戏时间，各自维护世界事件、怪物、掉落、刷新及场景状态。

```mermaid
classDiagram
    Account "1" *-- "0..5" Character
    Faction "1" o-- "1..*" WorldLine
    Character --> WorldLine : 绑定线路
    Character --> SceneInstance : 当前所在
    WorldLine "1" o-- "0..*" Guild
    Character "0..*" --> "0..1" Guild : 门派成员
    WorldLine *-- "0..*" SceneInstance
    SceneInstance --> MapDefinition
    MapDefinition --> TransferRule : 出口配置
    class LineKey {
        FactionId faction
        LineId line
    }
    class SceneKey {
        LineKey line
        MapId map
        InstanceId instance
    }
    WorldLine *-- LineKey
    SceneInstance *-- SceneKey
```

**方案**　用包含阵营的线路键避免不同阵营的同号线路碰撞。角色长期归属由绑定线路确定，所属阵营由该线路解析。若原版另存阵营字段，导入时校验一致性。当前位置从场景键解析，不用当前线路反推归属。门派资格看绑定线路，世界事件看实际所在线路。

| 操作 | 长期归属 | 运行时变化 |
|---|---|---|
| 选角后选线 | 保持 | 校验可进入的线路、地图和落点，再进入实例 |
| 同阵营临时换线 | 绑定线路及门派保持 | 切换当前线路，隔离原线路视野与事件 |
| 跨阵营访问 | 保留原身份 | 按敌对关系处理，不自动转籍 |
| 正式转线 | 必须先退门派，再修改绑定线路。跨阵营时同步改变所属阵营 | 目标落点可用且事务成功后再切换 |
| 跨图传送 | 保持 | 根据出口、条件和目标位置配置迁移，成功后清除原图召唤物 |

**传送方案**　先校验来源、条件、目标实例和导航落点，再预留目标对象标识。提交失败时释放预留，保留来源角色、召唤物和视野。成功后撤销原图可见性，完成目标注册并发布进入事件。崩溃恢复以已提交的场景键和落点为准。地图名、路线及目标坐标不得写入流程分支。

[早期世界规则](world-rules.md) 中关于区服映射、共享交易区、换线自动退队等是历史假设。门派绑定线路与跨阵营访问按本节设计，具体原版入口仍需核对。

### 时间与场景生命周期

- **已确认**　停服暂停游戏时间，重启不按现实停机时长补算。玩家离线而服务器仍运行时，Buff 和冷却继续倒计时。保存到期游戏时间和对应时钟检查点，区分过期与离线期间是否执行周期效果。
- **已确认**　场景可配置为常驻、无人休眠或无人后销毁。休眠唤醒只补算必要的到期状态，不重演每一帧战斗。线路事件独立推进。昼夜、天气和活动倍率优先核对原版服务端配置。
- **方案**　持久化游戏时钟检查点，写入计时状态时保证其时间基准可恢复。正常停服冻结新请求、提交剩余状态与时钟，再关闭存储。测试注入可控时钟和随机源。

### 账号与断线

**已确认**　每账号最多 5 个角色，仅允许一个角色在线。选角后选线。重复登录踢旧连接，意外断线默认保留 60 秒，可配置。保留期间角色正常受击、死亡、计时和参与仇恨。重连读取实时状态，超时才保存并离场。主动退出在非战斗时立即完成，战斗中等待脱战或倒计时结束。

**方案**　先校验身份，再递增会话代次使旧请求和迟到的断线回调失效。同一角色重连复用实体。改选其他角色须先完成旧角色离场，防止绕过战斗退出限制。存储故障时隔离待恢复操作，释放失效连接，避免旧写入覆盖新会话。共享仓库、货币等账号级能力只预留归属关系。

## 3 实体与战斗

### 实体身份与能力

```mermaid
classDiagram
    class EntityHandle {
        SceneKey scene
        ObjectId id
        Generation generation
    }
    Entity *-- EntityHandle
    Entity *-- Transform
    Entity <|-- Actor
    Actor <|-- Player
    Actor <|-- Monster
    Monster <|-- Boss
    Actor <|-- Summon
    Entity <|-- InteractiveNpc
    Entity <|-- PetVisual
    Entity <|-- Projectile
    Entity <|-- GroundItem
    Actor *-- AttributeSet
    Actor *-- SkillController
    Actor *-- BuffContainer
    Actor *-- MovementController
    Monster *-- ThreatTable
    Summon *-- ThreatTable
    Summon --> Player : 主人
    Player *-- Pet
    Player *-- Mount
    Pet --> PetVisual : 表现关联
    Player *-- Inventory
    Player *-- QuestBook
```

**方案**　长期存档使用角色 ID，临时目标使用场景、对象号和代次。每次延迟命中、指令或拾取前重新解析目标。对象号复用后旧投射物不得命中新怪。先按场景建立实体与观察者索引，压测后再决定空间分区。图中 PetVisual 表示表现职责，是否需要独立网络对象取决于原版协议。

| 已确认对象 | 行为 |
|---|---|
| 玩家、怪物、Boss、召唤物 | 共用移动、属性、生命、技能、Buff、伤害与死亡机制。玩家输入与 AI 决策都提交动作意图 |
| 宠物 | 等同养成装备，有模型跟随，出战才加属性，不参与战斗 |
| 坐骑 | 与宠物可同时存在。骑乘才加属性，无独立血量。提供主动技能，由玩家施放，当前不改变职业技能 |
| 召唤物 | 独立战斗实体。生成时按规则快照主人属性，之后主人属性变化不传递。可受击、死亡，部分拥有主动技能 |

**召唤物规则**　允许多个并存，达到上限时优先替换最早召唤的同类型对象。主人攻击、主人受击或自身受击会产生独立仇恨，平时不主动寻敌。技能可强制改变目标。脱战跟随，距离过远瞬移至主人附近的有效位置。主人死亡或跨场景时立即清除。数量、寿命、继承比例由配置表达。

**怪物规则**　支持主动警戒与被动反击，默认独立仇恨，特殊机制可以联动。固定站立、区域游荡、沿路线巡逻由 AI 配置选择。追击超限后脱战、返回出生点并恢复满血。刷新位置支持固定点或区域内有效落点。致死必须登记死亡和刷新，即使掉落计算失败也要可恢复，禁止用固定奖励掩盖配置错误。

### 属性与技能

**已确认**　职业升级自动成长与自由加点并存。洗点道具重置自由分配部分，保留自动成长。属性点与抗性点是两个独立余额。装备、出战宠物、骑乘坐骑、Buff 和被动技能提供属性修正。建议分别记录基础值、已分配点、来源修正和当前资源，派生值按配置重算，避免重登重复叠加。

| 资源依据 | 字段含义 | 尚不能推断的内容 |
|---|---|---|
| 玩家属性定义表 22 | 力量、体魄、元神、筋骨，抗定身、抗迷惑、抗流失、抗削弱。属性 37、38 分别记录可分配属性点和抗性点 | 抗性收益公式、洗抗性规则、单项可分配上限 |
| 表 41、206、207、212、223 | 法宝关联天赋树、天赋组、效果与阶级上限 | 玩家属性 39 基本天赋点数是否直接用于法宝。先不独立建立角色天赋系统 |

```mermaid
classDiagram
    Actor *-- SkillController
    SkillController *-- CooldownSet
    SkillController --> CastInstance
    CastInstance --> SkillDefinition : 固定版本
    SkillDefinition *-- SkillStage
    SkillStage *-- TriggerDefinition
    SkillStage --> BranchRule
    SkillSystem --> CastInstance : 推进
    SkillSystem --> TargetSystem : 复验目标
    SkillSystem --> EffectSystem : 按序执行
    EffectSystem --> ProjectileSystem
    EffectSystem --> BuffSystem
    EffectSystem --> CombatSystem
    ProjectileSystem --> TargetSystem : 到达判定
    BuffSystem --> EffectSystem : 周期事件
```

**方案**　技能定义按资源版本、组表和技能 ID 定位，段槽和触发序号保留原顺序。同一帧按来源顺序稳定执行。区分接受、接近、起手、支付、分支、释放、接触、结算与结束。一次支付只提交一次。起手距离、挥击范围、投射物落点分别判定。已发射的子物体和持续状态可在收招后继续，生命周期独立。

优先复用 [OnlineSkillRules](../src/XunXian.Gameplay/Combat/OnlineSkillRules.cs) 和 [SkillCatalog](../src/XunXian.Gameplay/Skills/SkillCatalog.cs)。测试覆盖多段与中断、回怒首末跳、互斥分支、飞行到达、嵌套爆炸、地面周期、重生后旧目标失效。未知事件保留原始证据及支持状态，不能把成功读表等同于正确执行。

### 掉落、队伍与经验

- **已确认**　组队共享一份掉落，支持自由拾取、轮流分配、队长分配、掷骰竞争。掉落生成、所有权、队员资格和物品分配分别处理。附近符合条件的队员共享经验。
- **自主设计**　组队享有经验加成，特定职业组合可提供全队加成，同职业不重复叠加。以符合条件的成员职业集合匹配配置。人数、职业组合、等级差、贡献权重和上限的具体公式待平衡验证，避免只按伤害奖励。此前举例的百分比不作为默认值。
- **方案**　掉落项使用稳定领取标识。领取者、物品变更及领取记录同事务提交，成功后再清理场景掉落并通知。重复请求返回既有结果，不能二次发放。

## 4 存档与恢复

**已确认**　采用 SQLite WAL，结构化数据与原版未知字节混合保存，在线角色由内存承载，当前不引入 Redis。保留 v11 导入导出和定期备份。以下是目标结构，当前文件和场景日志仍在使用。

```mermaid
erDiagram
    ACCOUNT ||--o{ CHARACTER_RECORD : owns
    CHARACTER_RECORD ||--|| CHARACTER_STATE : has
    CHARACTER_RECORD ||--o{ ITEM_INSTANCE : carries
    CHARACTER_RECORD ||--o{ LEARNED_SKILL : learns
    CHARACTER_RECORD ||--o{ QUEST_PROGRESS : tracks
    CHARACTER_RECORD ||--o{ TIMED_STATE : retains
    CHARACTER_RECORD ||--o| LEGACY_PAYLOAD : preserves
    CHARACTER_RECORD ||--o{ OPERATION_RECEIPT : commits
    CHARACTER_RECORD {
        int character_id PK
        int account_id FK
        int slot
        int home_line_key
        int revision
    }
    CHARACTER_STATE {
        int character_id PK
        int current_line_key
        int map_id
        int instance_id
        int saved_tick
    }
    OPERATION_RECEIPT {
        int character_id FK
        string operation_id
        int committed_revision
    }
```

**方案**　图仅列关键关系。线路键可映射为唯一内部键。账号槽位唯一，建角事务检查上限。角色状态同次提交位置、导航、资源和时间锚点。角色及操作号联合唯一，涉及多人时用同一个业务事务 ID 关联回执。线路事件与服务器时钟独立保存。未知字节附版本和来源，导出时用结构化字段覆盖已知部分，禁止由旧字节反写当前业务值。

| 类别 | 保存时机与失败语义 |
|---|---|
| 货币、物品、装备、交易、任务及奖励、技能学习、加点、转线、传送、死亡与复活 | 业务操作触发立即事务。检查归属、会话代次和预期修订，准备变更，提交后才发布结果。失败不得扣费、发奖或宣布成功 |
| 连续移动、普通伤害、回蓝、Buff 和冷却变化 | 内存逐帧更新，合并脏字段。停止移动、脱战和短周期检查点触发保存。间隔与可容忍回退量待测，不承诺逐帧落库 |
| 正常离线、断线超时、关服 | 保存剩余状态和时间锚点。较早排队的写入不能覆盖较新的即时事务 |

**恢复约束**

1. 当前角色文件与场景日志可能对同一位置给出不同答案。迁移时按已提交版本关联场景和角色，不能仅取最新坐标或用旧快照覆盖重放结果。切图失败不得恢复到未提交的目标图。
2. SQLite 接管一个字段后，它是该字段唯一的耐久来源。原日志仅按明确版本导入或用于诊断。禁止同一业务让两套存储各自独立确认成功。
3. 写入返回不确定时先查回执，再决定重试。单请求失败不能结束收包循环。断线清理不依赖故障日志继续追加成功，未决角色恢复前阻止旧会话再次写入。
4. 先用隔离副本验证导入、重启、回放、重复操作和 v11 未知字段往返。使用 SQLite 一致性备份接口，做恢复演练，保留切换前备份。WAL 不能替代业务幂等与恢复测试。

## 5 配置与脚本

### 数据边界

**已确认**　当前只支持手头的客户端版本，保留未来增加版本适配的空间。框架提供机制，具体内容来自有依据的原版资源或自建配置。客户端版本、原表、存档的字节序、编码、布局、列号及转换分别留在协议、资源、存档边界。玩法使用命名字段。见 [原版协议清单](native-client-protocol.md)。

**方案**　先统一 [ResourceCatalog](../src/XunXian.Resources/ResourceCatalog.cs) 与世界快照的资源选取。显式包、散装目录和覆盖层记录来源、优先级与版本。禁止同一快照中整表查询和单字段查询隐式使用不同来源。启动时核对地图、导航、出生标记、刷新引用和掉落依赖，报告具体缺失成员及受影响能力，禁止静默生成测试内容。

| 环节 | 产物与验证 |
|---|---|
| 现有读取入口 | 按版本投影强类型定义，保留来源表、成员、行键、记录序号和未知字段 |
| 离线提取 | 优先试做一组地图、NPC、刷新、掉落关联。与原资源逐项比对数量、引用、落点及实际生成行为 |
| 自建配置 | 导出可校验的数据包，运行时通过同一目录接口切换来源。通过等价测试后，逐模块解除在线 DPK 解析依赖 |
| 后续工具 | 表格适合批量数值，流程图和时间轴适合技能编排。编辑器与通用 Schema 延后，避免现阶段转换全部资源 |

### C# 模块热更新

**已确认**　玩法脚本使用 C#。开发环境监视源码并自动编译，正式环境由管理员加载已编译 DLL。技能、Buff、怪物、NPC、任务、副本和事件按模块发布。配置与脚本均支持校验、切换与回退。

```mermaid
flowchart LR
    Dev[开发环境源码] --> Build[独立编译]
    Build --> Check[接口与配置校验]
    Prod[正式环境受信 DLL] --> Check
    Check -->|通过| Switch[安全帧边界切换]
    Check -->|失败| Keep[继续使用原版本]
    Switch --> New[新实例取得新版本]
    Switch --> Old[旧实例保留原版本]
    Old --> Release[最后一个引用释放后尝试卸载]
```

**方案**　宿主共享稳定契约，模块通过接口交互，不直接引用其他热更 DLL 的具体类型。每个版本使用可回收的 AssemblyLoadContext。Runtime 保存可序列化的运行数据及版本引用。停止旧版本的订阅、计时器和后台任务，检查残留引用。程序集卸载是协作式的，加载上下文不提供安全隔离。

| 更新对象 | 生效规则 |
|---|---|
| 施法、投射物、Buff | 已开始的行为沿用旧配置，派生效果沿用来源版本。新施法使用新配置 |
| 副本 | 创建时绑定脚本版本，存量副本结束后释放。新副本使用当前版本 |
| 任务 | 默认采用新逻辑并保留既有进度。暂不实施进度结构迁移，不兼容变更应拒绝切换 |
| 其他资源与脚本 | 模块声明安全切换点和依赖版本。加载失败保持现状，回退只影响后续选择，不能撤销已提交的物品或奖励 |

## 6 交付计划

从已验证流程继续。每批交付同时记录接入范围、实际运行的测试、未合并入口、Python 依赖和下一步。不要为匹配类名批量搬文件。

| 顺序 | 交付与涉及入口 | 通过条件 |
|---|---|---|
| 1 运行故障 | 请求与发送异常隔离、死亡登记、资源来源检查 | 注入一次存储失败、单连接拥塞、掉落缺表。其他玩家仍可操作，死亡怪物仍可刷新，失败不误发奖励 |
| 2 在线世界 | 从 Gateway 迁出玩家注册、世界推进和战斗调度。复用 OnlinePlayer、OnlineWorld、SceneRefreshObjects | 不启动 UDP，通过同一服务接口驱动两名玩家进图、接近、战斗、死亡与刷新。移动输入和 Tick 不重复推进 |
| 3 归属与迁移 | 接通实际选线、传送、跨阵营、重连入口 | 同图同线可见、同图异线隔离。退门派前拒绝正式转线。跨图失败保留原状态。断线受击后重连状态一致，旧会话回调无效 |
| 4 持久化 | 先解决位置恢复与跨写者冲突，再分批用 SQLite 接管文件路径 | 覆盖写入失败、提交后回包前崩溃、重启重放、重复领奖、旧版本写回、停服时间冻结和备份恢复 |
| 5 配置与玩法 | 打通一组资源离线转换，补齐任务校验与奖励、追击、召唤及分配规则 | 同一输入得到可复现结果。任务条件不足不完成，条件满足只结算一次。怪物重生后旧命中失效 |
| 6 热更新与工具 | 模块契约、版本切换、GM 接口 | 测试编译失败、版本回退、存量副本与新副本并存、旧版本释放。后台界面和其他客户端版本另行安排 |

**基线证据**　[迁移验收](migration-checks.md) 在基线记录了带资源 333 项通过，独立检出无资源 322 项通过、11 项跳过。模拟双会话使用指定出生位置，不能证明场景 133 自动出生或原版双开可用。以上均为历史结果，不能当作本设计已经落地的证据。

**回归方法**　每批保留现有断言，按 [项目说明](../../README.md) 编译与专项测试，阶段结束执行完整回归。重要阶段独立检出 C# 工程验证，运行时不依赖 Python。Python 保留为行为参照，缺失的参考夹具单列。原版双客户端单独核对进图、模型、移动、转向、攻击、血量、尸体、拾取、刷新、跨图与重连。

## 7 待核对

下列事项不应从示例推导默认值，也不应阻塞已经明确的核心流程。

| 事项 | 需要补的证据 |
|---|---|
| 世界与账号 | 阵营与原版区服标识映射、共享区域、换线退队、门派地图入口、账号共享数据范围、正式认证 |
| 时间与实例 | 服务器时间配置、昼夜倍率、退出倒计时、休眠补算、离线周期效果及普通状态检查点间隔 |
| 宠物与召唤 | 宠物模型跟随由哪端驱动、召唤物瞬移后仇恨处理、继承比例和强制目标持续规则 |
| 怪物 | 返回出生点期间是否无敌、尸体拾取后保留多久、刷新从死亡还是尸体消失开始计时 |
| 掉落 | 单人归属是否取最后一击、保护期及到期行为、分配品质门槛、距离和资格判定时机 |
| 角色与技能 | 抗性计算、属性 39、法宝天赋、未解释触发器、队伍经验平衡及职业组合参数 |

新增结论应附原表或代码位置、样本、复现步骤及验证范围。产品选择与原版证据不一致时分别记录，明确本服采用哪种行为。
