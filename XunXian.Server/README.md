# 离线世界服务 · C# 14 / .NET 10

从仓库根目录执行 `Set-Location .\XunXian.Server` 后运行下列命令。服务与测试均只依赖 .NET 基础库，无 Rust、Cargo、原生插件和外部 NuGet 包。支持可信进程通过标准输入输出调用，也可在本机启动 UDP 网关。可单独复制整个工程目录。测试使用临时日志、UDP 本机回环和 `tests/fixtures` 中的最小配置样本。可选设 `XX_TEST_RESOURCE_ROOT` 为完整注册表目录的绝对路径复测。

打开 `XunXian.Server.slnx` 可同时加载 `src` 中的服务与 `tests` 中的回归程序。`tools` 存放离线构建脚本，`docs` 保存迁移和验证记录。

## 构建和回归

使用 .NET 10 SDK 构建和测试。

```powershell
dotnet restore XunXian.Server.slnx --configfile NuGet.Config
dotnet build XunXian.Server.slnx -c Release --no-restore
dotnet tests/bin/Release/net10.0/Tests.dll
$hostExe = 'dotnet'
$app = 'src/XunXian.Server/bin/Release/net10.0/Server.dll'
```

没有 SDK 时，Windows 可用 VS 18 Roslyn 5 的 `csc.exe` 和 .NET 10 运行时直接编译。脚本显式指定 C# 14，引用运行时托管程序集，不还原包。本机验证使用：

```powershell
$root = 'D:\02_工程\mc\runtime\dotnet10'
.\tools\offline.ps1 -DotnetRoot $root
$hostExe = Join-Path $root dotnet.exe
$app = 'bin/offline/Server.dll'
```

脚本可传 `-Compiler <csc.exe>`、`-ModulesOnly`、`-BuildOnly` 或 `-Filter realtime_messages_and_reopened_balances`。测试程序接受方法名片段，零匹配或有失败返回非零。单独运行 Tests.dll 时若默认 dotnet 不是 10，请将 `DOTNET_HOST_PATH` 设为对应 dotnet 可执行文件完整路径，供子进程使用。

## 入口

```powershell
$log = Join-Path $env:TEMP (New-Guid).ToString()
& $hostExe $app replay initial $log
& $hostExe $app replay resume $log
$world = Join-Path $env:TEMP (New-Guid).ToString()
& $hostExe $app worker $world 8
# 关闭上个进程的标准输入后再执行：
& $hostExe $app worker $world 8 --realtime
```

- `replay` 两阶段检查接管、旧写入、两人位置及业务号重试。`worker` 和 `replay` 前缀也可省略，兼容原两个入口的参数。视野半径为 1–65535。
- 普通模式输出 `READY 1`，每行 UTF-8 请求含 LF 至多 1024 字节，返回 `OK [数据]` 或 `ERR 代码`。关闭输入退出。可依次输入 `create-positioned 1 10 1.5 0 2`、`enter 1 10 0`、`expression 1 1 77`、`position3 1 10`。
- 角色与任务命令的请求字段、预期响应和可执行样例见 [tests/WorkerTests.cs](tests/WorkerTests.cs)。`World.cs` 处理账号、代际、修订、回执、视野和仇恨；`Roles.cs` 处理首登配置、背包和属性；`Trial.cs` 处理任务、怪物、掉落、伤害和延迟施法。
- 普通模式用 `world-step <毫秒> <停止> <暂停> <首次采样或-> <上限或->` 推进时钟。`scene-timer <毫秒> <步数>`、`scene-write <毫秒> <步数> <槽> <值>`、`entry-check <毫秒> <步数> <角色> <代际> <键> <槽> <预期值>` 安排事件，`scene-word <槽>` 查询。
- 实时模式输出 `READY 2`，按 40 ms 步长推进，拒绝 `world-step`，上述三个调度命令省略毫秒。调用方需在响应间处理 `EVENT timer ...` 和 `EVENT message <角色> <代际> <消息> <数值>`。
- `XX_ENTRY_TABLE` 指定独立表；也可设 `XX_RESOURCE_ROOT` 为注册表资源根。实时场景 `XX_SCENE_ID=71` 仅允许注册资源根，不可同时设独立表。启动校验 123、149 表对应场景和脚本绑定，使用 23 表键 481 的费用。双角色完整例见 `tests/EntryTests.cs`。

## 存档和边界

`XXNET01` 日志独占写入，按顺序记录持久命令、串联 SHA-256 校验并同步落盘。未完成尾行可截断，完整记录损坏拒绝打开；I/O 失败后关闭重开再核实。重启不保留在线成员、定时器或临时仇恨。日志没有压缩和快照，面向单进程离线试验。

旧 `XX80LOG1` 须另行转换：`& $hostExe $app import <旧文件> <全新目标路径>`。源文件只读，检查 60 字节记录、CRC32 和状态顺序，全部成功才发布目标；拒绝残尾和已存在目标。转换后用新路径启动。支持原型的 32 个事件标签；回归使用独立生成的 7 条记录样本，不等同于全量历史数据验收。不是旧 v11 或数据库导入器。

## 本机 UDP 网关

使用上面构建后的可执行文件。将环境变量分别指向主表 DPK、解包后的 scn 目录和本地存档目录。

```powershell
& $hostExe $app gateway --host 127.0.0.1 --port 7000 --dpk $env:XX_MAIN_ROOT --scenes $env:XX_SCENES --saves $env:XX_SAVES
```

可重复指定 `--line-port` 提供本机选线入口。单图可用 `--scene-id <场景号> --scene-navigation <area目录>`。新角色需要对应服类型的出生地图。缺图诊断、自动化证据和实机清单见 [迁移验收](docs/migration-checks.md)。仅在可信环境使用离线账号。
