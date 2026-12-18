# 技能框架后续演进计划

基线：`70fa726`（2026-12-18，全量回归 `435 passed, 0 failed, 0 skipped`）

本文记录在 **Batch A / B1 / B2 / B3a / B3b** 落地后，技能与战斗模块的后续推进批次、范围边界、验收标准与已知待收口项。详细验收流水仍归档在 [migration-checks.md](migration-checks.md)，协议字节布局归档在 [native-client-protocol.md](native-client-protocol.md)。

---

## 一、已完成基线（`44832ea` → `70fa726`）

| 批次 | 提交 | 核心落地 | 验证 |
|---|---|---|---|
| **Batch A** | `44832ea` | `NpcGroundMotion` 负相位与向下取整、`CombatEffects` 4 处偏差修复、投射物到期复检移除、Buff 取消/到期观察者广播、NPC 过期效果清理、`SkillRejection`/`CombatValueKind` 增量常量、`71 88`（31B）与 `71 81 mode=6`（29B）对齐 Python | 0 警告 0 错误，定向 113 通过 |
| **Batch B1/B2/B3a** | `34509de` | `ActorPosture`（`71 8E`，13B）、`TargetSkillStart`（`71 87`，15B）、`29 1B` `Mode` 解码；`CompiledSkillModels` / `SkillCompiler` / `SkillCatalog.CompileRanks` 与 `ISkillModuleV2`（`ContractVersion == 2`，过渡期保留 v1）；`PlayerAttributes`（HP `7` / MP `8` / 怒气 `9` / 当前体力 `10`）、Schema `4 → 5` `character_shield`、`CombatVitalsCheckpoint`、`CharacterWriteQueue` 合并保护、`SentryActor.Effects` 值修正为 `(ushort Group, double Deadline)` | 0 警告 0 错误，全量 418 通过 |
| **Batch B3b** | `70fa726` | `OnlinePlayer` 战斗内存权威态与脏版本、`Generation` 代次与 `CombatActorAdapter`、`OnlineGame` 检查点与关键同步写接线、`OnlineMovement` 移动打断；`SkillCastEngine` 统一段机（原子扣费、`10006` 跳段、`0x8000`/`0x10000`/`bit 1` 抢断与单槽缓冲、`ActiveMethodUnit`、`ISkillBehavior` 6 钩子、`ModuleLease` 租约）；`CombatEffects` 纯规则补齐（`StateDuration`、`AttributeStack`、`MethodDispels`/`DispelCursor`、`LossTimer`、`TraitRejection`/`SkillRejectionCode`、`IncomingBonus`/`MaximumHealth`） | 0 警告 0 错误，全量 435 通过 |

---

## 二、后续批次规划

### Batch C：标杆探针验收与运行时收口

目标：用**「罗刹 26 项 + 治疗 `5021` + 哨兵 `25124`（`6010`/`6011`）」**验证新框架已覆盖真实复杂度，且 `OnlineCasts` / `SkillCastEngine` 中**零职业硬编码**。

#### C1｜共享行为与罗刹 6 项 `ISkillBehavior` 钩子
- **共享跨职业行为**（不放入罗刹专属命名空间）：
  - `15`（防御）：入口按 `guard_since` 开关姿态，受击按接触时刻判定并结算防御消耗，同步 `71 8E`（`Guard = 6` / `Normal = 0`）。
  - `42`（闪身）：入口状态选段，释放侧结算体力、状态 `94` 免疫、方向投影与权威位移。
- **罗刹 6 项职业钩子**（替换/新建真正读表实现，其余 18 项走通用数据驱动内核）：
  - `2022`（五鬼搬运）：扣费后切槽 3，接触钩子分派状态与目标位移（不走普通扣血）。
  - `2026`（五鬼嘲讽）与 `2027`（五鬼迷乱）：共用嘲讽仇恨提顶与目标锁定（NPC 打断）；`2027` 保留场对象初始锚点、起始时间与脉冲段等级效果。
  - `2036`（五鬼嗜血）：复用 `AttributeStack`，按等级链读取当前层、替换为下一层并封顶，自然过期衰减。
  - `2038`（冥王心法）：按有效体力上限回体提交成功后，复用 `MethodDispels`/`DispelCursor` 驱散并替换增益。
  - `2062`（五鬼夺魂）：扣费后按 `HP × 100 < 阈值 × 有效最大 HP` 选分支并保存物理倍率，再交内核释放子物体。

#### C2｜运行时效果接线与既有待收口项
- **姿态状态机与 `IsDown`**：补齐玩家/NPC 浮空、倒地、起身、击退计时状态，让 `CombatActor.IsDown` 反映真实状态并广播 `71 8E`（含 `71 81` 落点校正）。
- **友方治疗/复活与周期效果**：
  - 放开 `OnlineCasts` 友方目标分支（治疗、Buff、复活）；
  - 接通 `29 1B` `Mode = 1`（接受复活邀请）/ `4`（拒绝）及 `71 BA 02` 弹窗协议；
  - 接通 HoT（如 `5021` 持续治疗，同族高优先级不被低优先级覆盖）与 DoT（如 `2043` 五鬼侵蚀，首击 + 周期 `LossTimer`）；
  - 接通 `71 91` 完整 `CombatValueKind`（暴击 `4/6`、幸运 `19`、护盾 `15/17`、治疗 `50/51/57/58`、抗性缩时 `52/53`）。
- **子物体递归与区域探测**：
  - 完善 `ActiveMethodUnit`：支持无 `20017` 的沿途周期探测（如 `2016`）、多层子体递归延迟（如 `2019` `300→301`、`2021` `6506→6507`、`2045`）与持续区域锚点。
- **既有债务收口**：
  - 将 `OnlineNpc` 的 `Generation` 和 `CareerState` 从 `CombatActorAdapter.OnlineNpcCombatState` C# 14 扩展属性迁为 `OnlineNpc.cs` 正式实例属性；
  - 评估复活同步写是否将护盾纳入同事务；
  - 核对药品技能 `16`（活血药）与 `17`（回生水），逐步按原始技能时序统一，去掉 1 秒兜底。

#### C3｜v1 契约退役与标杆集成测试
- 升级 `WorldModuleTests`（含 `skill_projectile_keeps_module_version_until_impact`）及 `Phase4eRealResourceVerificationTests` 到 `ISkillModuleV2` / `SkillCatalog`。
- `WorldModules` 正式移除 `ModuleDomain.Skill` 对 `ContractVersion == 1` 的过渡兼容；清理或归档旧 `Server.IOnlineSkillRules` / `OnlineSkillRules.cs`（确认无外部调用方）。
- 新增真实 DPK 端到端标杆测试：
  - 罗刹 26 项全量编译校验 + 关键运行时行为断言；
  - 治疗 `5021` HoT 优先级/每跳上限/死亡取消/发送失败不吞跳；
  - 哨兵 `25124`（`6010`/`6011`）命中与移出扇区对照。

---

### Batch D：全职业逐个替换占位桩（按需分批）

现状：`XunXian.Gameplay/Careers/` 下 11 个文件中，仅 `RideSkills.cs` 真正读表（缺 `RideContact`/`RideBranch`）；其余 10 个为手写 DTO/占位桩（其中 `TianjunSkills`、`WindSkills`、`ScrollSkills` 存在与 Python 不一致的职业/技能 ID 映射）。

原则：**按职业逐个推翻占位桩，替换为「真读表编译器 + `ISkillBehavior` 钩子 + 对应 `ICareerStateComponent`」**，严禁把职业硬编码塞回 `OnlineCasts` / `SkillCastEngine`：

1. **罗刹 / 力士**（Batch C 标杆完成后收尾 `WarriorSkills.cs` / `RangedSkills.cs` / `ScrollSkills.cs`）。
2. **御剑**（飞剑组 `63–66`、剑鸣产剑、剑阵脉冲）。
3. **奇门**（印记衰减、遁甲位移、召唤兵/天兵及 `4A 0A` / `29 8D` / `29 8E` / `71 F1 2D` / `71 85` flag 20/21 / `71 BA B4/B5/B6` 召唤物协议）。
4. **天君**（战旗、地面脉冲、符咒飞行、直接治疗/复活 `3035/3025/5023/5024/5012`）。
5. **控火 / 掌电 / 乘风 / 幽冥 / 乾坤**（逐个按 Python `*_skills.py` 对照迁移）。
6. **骑乘战斗**（补齐 `RideSkills.cs` `RideContact` / `RideBranch` / `ride_rejection` 与坐骑 0 帧跳段）。

---

### Batch E：原版客户端实机联调与外围协议采证

以下项**无法仅靠 Python 参考或单测替代**，需配合原版问道 95 客户端（及旧服 VM 抓包）确认：

1. **线格式实机复验**：
   - `71 88`（31 字节）及 `Method` 高位 `0x80 | slot` 跳段动作表现；
   - `71 81 mode=6`（29 字节）复活与击退落点；
   - `71 8E`（13 字节）格挡/击退/倒地/击飞/起身表现；
   - `71 91` 暴击/治疗/护盾吸收/抗性缩时飘字颜色与位置；
   - 回生水（技能 17）起手/结束 `71 88`/`71 87` 动作表现。
2. **Python 网关未实现的 C→S 协议采证**（Schema 4 表结构 `character_skill` / `character_shortcut` 已就绪）：
   - 技能学习/升级 C→S 请求（Python 仅有 S→C `71 BA 0D`）；
   - 快捷栏保存/拖动 C→S 请求（Python 仅有 S→C `71 BA 13`）。
3. **热路径与多端稳定性**：
   - 补齐可靠发送窗口背压（类似 Python `pending_npc_hits` / `missed_push`）；
   - 原版双开实机验证打怪、抢归属、击杀隔离、PVP、治疗/复活、移动打断与断线重连恢复；
   - 在 Batch C 完成后执行一次仓库外独立克隆构建与全量回归。

---

## 三、开发与验收约定

- 每次改动前以 `git status --short` 与 [migration-checks.md](migration-checks.md) 为准；不提交未跟踪的本地研究文件（如根目录 `skill-system-architecture.html`）或 `.artifacts/` / `.idea/`。
- 每完成一个逻辑批次，更新 [migration-checks.md](migration-checks.md) 并执行 Release 编译（0 警告 0 错误）与对应专项/全量回归；仅在明确授权后执行 `git push` 或操作线上/数据库环境。
