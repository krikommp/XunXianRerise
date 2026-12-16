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

## 继续开发

- [服务端目标架构、玩法约定与迁移计划](XunXian.Server/docs/server-design.md)
- [迁移进度与待办](XunXian.Server/docs/migration-checks.md)
- [场景命令](XunXian.Server/docs/scene-worker.md)
- [Python 对照源码](reference/python/README.md)
- [资源与验证依据](reference/research/README.md)
- [开发约定](AGENTS.md)
