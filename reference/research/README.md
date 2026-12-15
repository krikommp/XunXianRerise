# 迁移依据与外部样本

[代码清单](../../XunXian.Server/docs/python-inventory.md)和[依赖清单](../../XunXian.Server/docs/python-dependencies.md)记录了对照模块。`reference/python/runtime/playerbots-evidence/research/control/world-analysis-plan/resource-loader/` 内保留原始 Python 实现和验证脚本。完整历史研究资料和未迁移玩法资源仍需单独保存。

| 输入 | 主要验证路径 |
|---|---|
| `server-mb-current.dpk` | `DpkDirectory` 和 `DpkPackage` 按名称与根块对照，`FuryArchiveFixture` 校验 11 个成员 |
| `scene-tests.tar.gz` | `DynamicArchiveTests` 校验活动表与索引，`SceneArchiveTests` 和 `DoorArchiveTests` 使用四个场景的标记、导航及地形 |
| `verification/participation-method` | `EventStateTests` 对照 827 条参与方式 |
| `verification/phase-notices` | `NoticeReferenceTests` 对照 581 条公告记录与 31 条客户端文本 |

资源包仅供本地离线复测，文件清单见 [resources.sha256](../../tools/resources.sha256)。保留原始场景目录结构，原始宿主配置由只含线路索引与类型的合成样本替代。场景 300 使用 fb_menpai，区域为 3000。fb_bangpai01 用于独立导航验证。完整实服流程仍需另行验收。
