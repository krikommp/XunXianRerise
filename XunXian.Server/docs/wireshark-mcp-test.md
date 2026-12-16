# 用 Codex 分析寻仙本地协议记录

Windows / PowerShell · 独立测试手册 · 2026-12-16

先用一个**不联网、四帧、结果已知**的合成样本，检查 Codex 能否通过 Wireshark MCP 准确读取 UDP 数据。再换成自己的本地测试服记录，核对选角时序。第一轮无需游戏客户端、服务端、账号或管理员权限抓包。

| 测试层次 | 通过后能说明什么 | 不能证明什么 |
|---|---|---|
| 合成 PCAP | TShark、MCP、Codex 对帧号、方向、时间和字节长度的理解一致 | 寻仙协议已经解码 |
| 本地 Gateway 记录 | 本次运行中实际发送和接收了哪些数据报 | 一个数据报对应一条业务消息 |
| 应用层对照 | 当前版本的具体请求、回包与画面变化可以关联 | 原版所有角色槽位及未知回包的语义 |

## 1　选工具和测试目录

首选 [bx33661/Wireshark-MCP](https://github.com/bx33661/Wireshark-MCP)，上游提供 Codex 项目级安装命令。备选 [khuynh22/mcp-wireshark](https://github.com/khuynh22/mcp-wireshark) 支持离线查看 UDP 会话，但工具名和安装命令不同。首轮只装一种。需要协议设计参考时可另读 [network-protocol-skill](https://github.com/TheFoxOverflow/network-protocol-skill)。

TShark 负责从文件读取事实，MCP 让 Codex 调用这些能力。Skill 可以固化分析步骤，首次验证无需自建 Skill，也不用改服务端。

使用独立空目录，避免修改正在开发的仓库或覆盖现有配置。以下命令在同一个 PowerShell 窗口中依次执行。若目录已存在，请改用新的目录名。

```powershell
$lab = Join-Path $HOME 'XunXian-Pcap-Lab'
New-Item -ItemType Directory -Path $lab -ErrorAction Stop | Out-Null
Set-Location -LiteralPath $lab
python --version
$tsharkDir = Join-Path $env:ProgramFiles 'Wireshark'
if (Test-Path (Join-Path $tsharkDir 'tshark.exe')) {
    $env:Path = "$tsharkDir;$env:Path"
}
Get-Command tshark -ErrorAction Stop
tshark --version
```

上游要求 Python 3.10+ 和可从 PATH 找到的 TShark。缺少时从 [Python 官网](https://www.python.org/downloads/windows/) 和 [Wireshark 官网](https://www.wireshark.org/download.html) 获取。安装 Wireshark 时勾选 TShark。只读已有文件不需要实际监听网卡。记录版本，确认工具路径后继续。

## 2　生成四帧离线样本

以下脚本只使用 Python 标准库，在当前目录新建 `fixture.pcap`。它只写文件，不发送网络数据。地址使用文档示例网段，端口和内容均为虚构。若同名文件已存在，脚本会停止，避免覆盖。

```powershell
@'
from pathlib import Path
from struct import pack, unpack
from ipaddress import IPv4Address

def checksum(header):
    n = sum(unpack("!10H", header))
    while n >> 16:
        n = (n & 65535) + (n >> 16)
    return (~n) & 65535

client = (IPv4Address("192.0.2.10").packed, 41000)
server = (IPv4Address("192.0.2.20").packed, 42000)
events = [(0, client, server, b"LIST"),
          (40, server, client, b"PREVIEW-A"),
          (45, server, client, b"PREVIEW-B"),
          (50, server, client, b"END")]
with Path("fixture.pcap").open("xb") as out:
    out.write(pack("<IHHIIII", 0xa1b2c3d4, 2, 4, 0, 0, 65535, 101))
    for i, (ms, src, dst, body) in enumerate(events, 1):
        udp = pack("!HHHH", src[1], dst[1], 8 + len(body), 0) + body
        ip = pack("!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp), i, 0,
                  64, 17, 0, src[0], dst[0])
        raw = ip[:10] + pack("!H", checksum(ip)) + ip[12:] + udp
        out.write(pack("<IIII", 1700000000, ms * 1000, len(raw), len(raw)))
        out.write(raw)
'@ | python -B -
Get-FileHash -Algorithm SHA256 .\fixture.pcap
```

样本应为 225 字节，SHA-256 为 `894d1d36dafe603509b66568075008633f867dc936f8d044d154bb6d95810901`。

**先用 TShark 建立对照值。** 这里的 `udp.length` 包括 8 字节 UDP 头，`frame.time_relative` 单位是秒。下表已换算为毫秒。

```powershell
tshark -n -r .\fixture.pcap -Y udp -T fields -E header=y -e frame.number -e frame.time_relative -e ip.src -e udp.srcport -e ip.dst -e udp.dstport -e udp.length -e udp.payload
```

| 帧 | 相对时间 ms | 方向 | UDP 长度 | 载荷字节 | 合成内容 |
|---:|---:|---|---:|---:|---|
| 1 | 0 | 41000 → 42000 | 12 | 4 | LIST |
| 2 | 40 | 42000 → 41000 | 17 | 9 | PREVIEW-A |
| 3 | 45 | 42000 → 41000 | 17 | 9 | PREVIEW-B |
| 4 | 50 | 42000 → 41000 | 11 | 3 | END |

预期共 4 帧、一个双向 UDP 会话、载荷共 25 字节。第 2 和第 3 帧长度相等但内容不同，不能去重。示例中的 END 只用于测试排序，不能据此认定原版存在列表结束包。

## 3　安装和验证 Codex 接入

以下步骤从 PyPI 安装第三方软件并写入**测试项目**的 MCP 配置。先核对上游仓库与包来源，在新建的测试目录中操作。命令按上游 README 整理，版本变化时以本机帮助为准。

```powershell
python -m venv .venv
$env:Path = "$(Join-Path $lab '.venv\Scripts');$env:Path"
python -m pip install wireshark-mcp
python -m pip show wireshark-mcp
Get-Command wireshark-mcp
wireshark-mcp install --client codex --scope project --dry-run
```

检查预览中的配置目标和启动命令。确认作用域为测试目录、启动程序指向预期环境后再执行下一行。若希望暂不接入 Codex，到上一步为止即可。

```powershell
wireshark-mcp install --client codex --scope project
```

在 Codex 中打开该测试目录并新建会话。若需要信任项目，先检查生成的配置。桌面应用可能不继承 PowerShell 临时 PATH。启动失败时核对项目配置使用的可执行文件路径以及 MCP 进程能否找到 TShark，必要时使用虚拟环境中的绝对路径。测试结束后可在项目配置中仅停用本次新增的 MCP 条目。

**将下面这段单独发给测试会话。** 不要先给它上面的答案表，便于检查是否真的读了文件。

> 请仅使用 Wireshark MCP 离线读取当前项目的 fixture.pcap，不读其他文件，不用命令行代替 MCP，不启动实时抓包。先用 wireshark_open_file 打开，再用 wireshark_extract_fields 或等价工具取出每帧的帧号、相对时间、源与目的地址和端口、UDP 长度及 UDP 载荷。按帧号输出时间线，时间换成毫秒，另列实际载荷字节数与可打印文本。统计双向会话数和总载荷长度，找出长度相同但内容不同的帧。列出实际调用的工具名。字段取不到就明确指出，不推测业务含义。

**通过条件**　工具调用可见，逐帧结果与第 2 节一致。只返回会话摘要或让模型猜内容均算未通过。若当前版本不能导出载荷，单列为工具能力缺口，保留其余字段对照结果。

## 4　换成本地游戏测试记录

只用自己有权分析的本地测试服与测试账号。推荐先在本机回环环境复现一次空账号查询，再用已有单角色的测试账号复现一次查询、选角和返回。保持客户端版本、线路和服务端提交一致。不要为了做对照修改实际角色存档。

1. **准备记录**　已有授权 PCAP/PCAPNG 可直接使用。若客户端和测试服都在本机，在 Wireshark 选择回环接口，按实际测试端口限制范围。记录开始、点击选角和画面变化的时间。只读文件测试不需要安装抓包驱动，Windows 实时回环采集通常需要 Npcap。
2. **限定数据**　仅保留本次测试范围。原始流量可能包含登录凭据、会话信息和个人数据。原始包留在本机，先用 TShark 导出不含载荷的元数据。即使 MCP 本地运行，返回给模型的内容也可能离开本机。不要把真实账号、原始登录包、密钥、存档或完整业务载荷发给模型或提交 Git。
3. **核对应用层**　用自有网关已有的脱敏日志或测试断言，与帧时间对照。建议记录方向、通道、消息类型、应用层序号、角色匿名代号、处理结果和相对时间。缺少记录就写“无法判断”。不要在密文中搜索命令号。可靠重传、聚合和分片会使数据报数与应用消息数不同。
4. **验证界面**　分别记录界面出现的角色数、实际可选的角色、点击后的结果及是否进入下一阶段。服务端生成消息、网络发出和客户端显示是三个不同观测点。

下面的命令只输出指定本地端口的 UDP 帧元数据。端口使用受测程序的实际值。若选线和世界走不同端口，应分别检查并保留原始帧号。

```powershell
$sample = Read-Host '输入本地测试记录的完整路径'
$portNumber = [uint16](Read-Host '输入实际 UDP 端口')
tshark -n -r $sample -Y "udp.port == $portNumber" -T fields -E header=y -e frame.number -e frame.time_relative -e udp.srcport -e udp.dstport -e udp.length
```

### 第一个研究问题：选角界面如何得到角色列表？

下表参考仓库提交 `16cff8b` 的 [原版协议清单](native-client-protocol.md) 与 [大厅处理器](../src/XunXian.Gateway/Handlers/LobbyPacketHandler.cs)。复制手册到其他目录后，链接对应原仓库 `XunXian.Server/docs` 与 `XunXian.Server/src`。

| 观察点 | 当前 C# 原版客户端路径 | 要记录的证据 |
|---|---|---|
| 大厅请求 `04 01` | 请求角色信息 | 进入界面前后由谁先发，是否重复请求 |
| 服务端 `70 04 00` | 有角色时发送一个角色预览 | 同一次查询的次数、匿名角色代号、相对顺序 |
| 服务端 `70 04 01` | 查询结果。当前空角色返回零 ID，有角色时跟在预览后 | 结果码与角色代号，不预设它是列表结束标记 |
| 大厅请求 `04 04` 与服务端 `70 04 04` | 请求选择角色及回复结果 | 所选代号是否出现在预览中，界面是否继续 |

**证据边界**　当前服务端按单角色路径处理。空角色与单角色测试可以建立本地基线。要确认多角色布局，需要同版本、已知能展示多个角色的授权应用层样本或独立实机对照。合成文件中人为放入的两条预览不能证明原版支持这种发送顺序。

### 第二轮给 AI 的提示词

> 只分析我提供的脱敏元数据、应用消息摘要和界面观察。分别列出“网络帧事实”“应用层已确认”“界面结果”“待验证假设”。对比空账号和单角色的时序，标明每个判断所依据的帧号或日志序号。无法将帧唯一关联到消息时保留候选范围。不要把重传算成新角色，不要猜测加密载荷或未观察到的消息。最后指出确认多角色展示还缺什么证据。

## 5　排查与交付

| 现象 | 先检查 |
|---|---|
| TShark 找不到或只有命令行能用 | 同一环境下检查 `Get-Command tshark`，比较桌面应用和命令行的 PATH |
| Codex 没有工具 | 核对打开的项目目录、配置作用域、MCP 启动路径与报错。先恢复四帧样本测试 |
| 帧数不一致 | 清除额外过滤条件，核对同一份文件的 SHA-256、工具的分页和返回上限 |
| 实机记录只有 UDP 字节 | 按网络层结果报告，回到自有网关的具名请求与发送记录核对语义 |
| 结果看似完整却与画面不符 | 核对起止时间、回环接口、实际端口、丢包统计与应用处理结果。抓包工具报告零丢包也不能证明业务流程完整 |

复制以下模板填写即可。只分享脱敏结果，不附原始游戏包。

```text
日期 / Windows / Python / TShark / MCP 版本
Codex 是否实际调用 MCP，工具名
合成样本 SHA-256 / 帧数 / 总载荷 / 相同长度不同内容的帧号
客户端版本 / 服务端提交 / 场景（空角色、单角色或其他）
时间 ms | 方向 | 帧号 | 应用序号 | 消息类型 | 匿名角色 | 界面变化
已证实
未通过或无法判断
下一次只改变哪个条件
```

工具参考：[TShark 官方参数](https://www.wireshark.org/docs/man-pages/tshark.html) · [UDP 字段表](https://www.wireshark.org/docs/dfref/u/udp.html) · [Wireshark-MCP 安装说明](https://github.com/bx33661/Wireshark-MCP#readme)
