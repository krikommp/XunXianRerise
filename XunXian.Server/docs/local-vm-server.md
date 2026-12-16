# 启动本地寻仙 VM 服

本机的旧版寻仙服运行在 QEMU 的 Ubuntu 虚拟机里。开服入口仍在旧工作区 `D:\02_工程\巡线`。Rerise 中的 `resources/server-vm/` 保存系统盘、启动 ISO 和 Ubuntu 基础镜像。旧运行目录通过兼容链接访问同一份系统盘和启动 ISO。

## 开服和检查

双击 `D:\02_工程\巡线\启动服务端.cmd`。从 PowerShell 启动可以持续看到进度和错误。

```powershell
Set-Location -LiteralPath 'D:\02_工程\巡线'
& 'C:\Python314\python.exe' .\runtime\control.py start
& 'C:\Python314\python.exe' .\runtime\control.py status
```

启动脚本先启动 QEMU，再等待 Ubuntu 的 SSH，然后检查或启动游戏线路。状态里 `database_up`、`stack_status.world_ready` 和 `stack_status.trade_ready` 都为 `true` 后可以登录。也可以双击 `查看服务状态.cmd` 查看这些字段。

## 连接客户端

双击旧工作区的 `启动游戏.cmd`，它会开服并打开已有本地接入配置的 `client/MhXunxian` 客户端。游戏入口为 `127.0.0.1:3100`，注册页为 `http://127.0.0.1:18080/`。Rerise 的 `resources/client-95/` 是问道 95 参考客户端，当前入口使用的是 `client/MhXunxian`。

## 关服和排查

- 关服使用旧工作区的 `关闭服务端.cmd`，或在旧工作区运行 `& 'C:\Python314\python.exe' .\runtime\control.py stop`。脚本会停止游戏服务，再通知 Ubuntu 正常关机。
- 如果 Ubuntu 或 SSH 等待超时，先看 `D:\XunxianLocal\vm\qemu-error.log` 和 `D:\XunxianLocal\vm\serial.log`。
- 如果 QEMU 报游戏端口已被占用，检查本机 `3100` 的监听进程。Rerise 的 C# 本地联调也可使用该端口。
- Rerise 的 VM 文件和旧路径上的链接共用同一份可写系统盘。通过旧工作区入口启动这份 VM 一次即可。
