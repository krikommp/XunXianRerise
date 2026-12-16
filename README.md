# XunXianRerise

寻仙服务端从 Python 迁移到 C# 14 / .NET 10 的开发仓库。当前提供本地离线场景进程、实时 Worker 和自定义回归测试程序。完整客户端网关、AI、脚本和副本仍在迁移。

## 快速开始

Windows 上安装 Git 和 .NET 10 SDK，在 PowerShell 运行以下命令。无需安装 Python、Git LFS 或外部 NuGet 包。

```powershell
git clone https://github.com/krikommp/XunXianRerise.git
Set-Location XunXianRerise
.\tools\setup.ps1
.\tools\build.ps1
.\tools\test.ps1 -NoBuild
.\tools\run.ps1
```

最后一条命令启动临时 Worker、查询活动状态并退出。默认环境应输出 `READY 2` 和 `OK disabled`。可用 `dotnet build XunXian.Server/XunXian.Server.slnx -c Release` 直接编译。测试使用 `Tests.dll`，由脚本调用。

## 恢复完整离线测试

另行保管 `XunXianRerise-resources.zip`。把它放在克隆目录根部，或用 `-ResourceZip` 指向本地副本。首次安装会验证 ZIP 并解压到 `resources/`，以后验证展开文件的 SHA-256。更换版本时先将已有资源目录移到仓库外备份。

```powershell
.\tools\setup.ps1 -ResourceZip 'D:\Backup\XunXianRerise-resources.zip'
.\tools\test.ps1 -Full
```

纯源码验收基线为 266 项通过、6 项跳过。带包基线为 272 项通过、0 项跳过。`-Full` 在缺少资源或跳过测试时报告失败。资源包含原始主表 DPK、裁剪后的地图和动态表、合成线路配置、三份冻结参考。线路配置只模拟宿主类型，原始部署配置及完整服务器恢复包需单独备份。资源不随公共仓库分发。

## 原版客户端本地联调

从仓库根目录运行 `./tools/start-client-test.ps1`。在本地巡线工作区能自动找到已有的测试客户端，其他目录可用 `-ClientPath` 指定 `release/tty3d.exe`。脚本先构建并启动纯 C# 网关，再打开客户端。需要时通过 `-SceneNavigation` 传入目标场景的 `area` 目录，通过 `-DpkPath` 指定主表 DPK。

账号和密码仅在本次运行时输入。默认等你看到登录界面并选中账号框后再发送按键。可用 `-LoginDelaySeconds 15` 启用定时填写，或用 `-NoAutoLogin` 手动登录。脚本检查前台进程是否为刚启动的客户端，登录结果请看客户端。`-ServerOnly` 仅启动网关。服务器日志和默认测试存档写入已忽略的 `.local-client-test/`，启动时会显示 PID 和日志位置。

## 启动本地 VM 服

开服、查看线路状态、连接客户端和关服见 [本地 VM 开服说明](XunXian.Server/docs/local-vm-server.md)。

## 继续开发

- [服务端目标架构、玩法约定与迁移计划](XunXian.Server/docs/server-design.md)
- [迁移进度与待办](XunXian.Server/docs/migration-checks.md)
- [场景命令](XunXian.Server/docs/scene-worker.md)
- [Python 对照源码](reference/python/README.md)
- [资源与验证依据](reference/research/README.md)
- [开发约定](AGENTS.md)
