# 原版客户端协议与业务调用图

本文按 2026-12-17 源码整理，范围是线路入口、登录、线路列表、查角、创角、预览、选角、进图和返回选角。背包、私聊和世界循环的验收见 [Gateway 业务迁移验收](gateway-runtime-checks.md)。

```mermaid
classDiagram
    direction LR

    class LocalLineHost {
        XunXian.Gateway
    }
    class LineProtocol {
        XunXian.Gateway
        +Decode(bytes)
        +Encode(bytes)
    }
    class NativeGatewayHost {
        XunXian.Gateway
    }
    class NativeTransport {
        XunXian.Gateway
        +OpenFrame(bytes)
        +DecodeVn2(bytes)
    }
    class NativeAppCodecs {
        XunXian.Gateway
    }
    class IClientRequest {
        XunXian.Gateway
        <<interface>>
    }
    class ILobbyRequest {
        XunXian.Gateway
        <<interface>>
    }
    class GmsCreateCharRequest {
        XunXian.Gateway
        <<record>>
    }
    class ServerMessage {
        XunXian.Gameplay namespace XunXian.Protocol
        <<abstract record>>
    }
    class GatewayPacketHandlers {
        XunXian.Gateway
    }
    class LobbyPacketHandler {
        XunXian.Gateway
    }
    class GatewayLobby {
        XunXian.Gateway
    }
    class GatewayWorldEntry {
        XunXian.Gateway
    }
    class GatewayPeerSession {
        XunXian.Gateway
    }
    class OfflineCharacters {
        XunXian.Runtime
    }
    class CharacterDirectory {
        XunXian.Runtime
    }
    class OfflineControlPlane {
        XunXian.Runtime
    }
    class NewCharacterSetup {
        XunXian.Gameplay assembly, Server namespace
    }
    class CharacterCreation {
        XunXian.Runtime
    }
    class CharacterPreview {
        XunXian.Gameplay assembly, Server namespace
    }
    class SavedLocation {
        XunXian.Persistence
    }
    class SaveDocument {
        XunXian.Persistence
    }
    class OnlineGame {
        XunXian.Runtime
    }
    class GatewayApplication {
        XunXian.Server
    }
    class WorldDelivery {
        XunXian.Runtime
    }

    LocalLineHost --> LineProtocol : decode route traffic
    LineProtocol --> NativeGatewayHost : world endpoint and ticket
    NativeGatewayHost --> NativeTransport : frame and reliable channels
    NativeTransport --> NativeAppCodecs : application payload
    NativeAppCodecs ..> IClientRequest : decode once
    ILobbyRequest --|> IClientRequest
    GmsCreateCharRequest ..|> ILobbyRequest
    GatewayPacketHandlers --> NativeAppCodecs : dispatch and encode
    GatewayPacketHandlers --> LobbyPacketHandler : lobby request
    GatewayPacketHandlers --> GatewayPeerSession : bind connection state
    LobbyPacketHandler --> CharacterDirectory : account and character use cases
    OnlineGame --> CharacterDirectory : lobby and world entry
    GatewayApplication --> OnlineGame : configure resources rules and persistence
    NativeGatewayHost --> OnlineGame : run world clock and report disconnects
    OfflineCharacters --> CharacterDirectory : compatibility facade
    CharacterDirectory --> OfflineControlPlane : ownership and save access
    OnlineGame --> SavedLocation : resolve stored line and position
    SavedLocation --> SaveDocument : parse v11 fields
    CharacterDirectory --> NewCharacterSetup : build character save
    CharacterDirectory ..> CharacterCreation : return created identity and save
    CharacterDirectory --> OfflineControlPlane : commit created character
    LobbyPacketHandler --> OnlineGame : restore candidate and start
    GatewayPacketHandlers --> OnlineGame : world commands and exit
    OnlineGame ..> WorldDelivery : produce typed results
    GatewayPacketHandlers --> GatewayLobby : encode line and preview
    GatewayPacketHandlers --> GatewayWorldEntry : encode world messages
    GatewayLobby --> CharacterPreview : original-client projection
    GatewayWorldEntry --> CharacterPreview : world-load projection
    NativeAppCodecs ..> ServerMessage : typed outbound dispatch

    note for LobbyPacketHandler "Owns lobby protocol state, selected line, start transaction, connection binding and reply order."
    note for NativeAppCodecs "Owns command IDs, lengths, offsets, byte order, VN2 and route framing."
    note for IClientRequest "GmsCreateCharRequest retains Reserved without inferred meaning."
```

## 主要调用路径

线路入口由 `LocalLineHost` 与 `LineProtocol` 校验并解出选线数据，成功后客户端携带票据连接 `NativeGatewayHost`。传输帧和可靠通道由 `NativeTransport` 处理，`NativeAppCodecs` 将应用字节解成请求 record。

登录请求由 `GatewayPacketHandlers` 分发到 `LobbyPacketHandler`。Gateway 将账号和角色用例交给 Runtime 的 `CharacterDirectory`，该服务通过 `OfflineControlPlane` 查询归属和存档。创角由该服务分配角色号，调用 Server 装配的 `NewCharacterSetup` 生成初始存档，再提交控制面并返回 `CharacterCreation`。`OfflineCharacters` 保留为既有调用者的兼容门面。线路列表和角色预览以消息 record 交给 `GatewayLobby` 编码。预览投影由 Gameplay 的 `CharacterPreview` 执行，存档字段和线路位置由 Persistence 的 `SaveDocument`、`SavedLocation` 读取。

选角与选线校验后，`LobbyPacketHandler` 在开始游戏事务确认时调用 `OnlineGame.Start`。Runtime 决定复用在线实体或首次进场，并提供世界消息、存档载荷及按编号排序的属性快照。Gateway 处理旧连接接管，按客户端类型排列并编码进图消息。返回选角请求分发到 `OnlineGame.RequestExit`，成功退场时 Gateway 清理连接选中状态，原版客户端依次收到退场通知和大厅成功回复。

## 边界与证据

Gateway 保留线路与世界传输、握手和可靠通道、应用协议编解码、连接及会话绑定、按类型分发、目标客户端消息投影与发送顺序。Runtime 的 `CharacterDirectory` 负责账号映射、角色归属、角色号分配和创建提交。`OnlineGame` 负责角色恢复、在线世界步进、断线保留和传送存档。Server 的 `GatewayApplication` 装配世界、资源、规则和存储。

创角请求中的 `Reserved` 是具名原值，业务不解释。传输字段、编码和偏移仍由 Gateway 的协议边界管理。

登录至进图、原版创角和同连接重选人物已有 2026-12-17 问道 95 客户端实测记录。本轮重新运行了原版格式与本机 UDP 测试。见 [迁移检查](migration-checks.md)、[协议清单](native-client-protocol.md) 与 [Gateway 业务迁移验收](gateway-runtime-checks.md)。
