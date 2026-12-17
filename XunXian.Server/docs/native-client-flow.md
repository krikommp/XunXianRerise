# 原版客户端协议与业务调用图

本文按 2026-12-17 工作区源码整理，范围是线路入口、登录、线路列表、查角、创角、预览、选角、进图和返回选角。协议格式、业务编排和运行时状态按当前项目实际归属展示。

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
        XunXian.Gateway namespace XunXian.Protocol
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
    OfflineCharacters --> CharacterDirectory : compatibility facade
    CharacterDirectory --> OfflineControlPlane : ownership and save access
    LobbyPacketHandler --> SavedLocation : read selected character line
    SavedLocation --> SaveDocument : parse v11 fields
    CharacterDirectory --> NewCharacterSetup : build character save
    CharacterDirectory ..> CharacterCreation : return created identity and save
    CharacterDirectory --> OfflineControlPlane : commit created character
    LobbyPacketHandler --> OnlineGame : enter resume exit and save
    OnlineGame ..> WorldDelivery : produce typed results
    GatewayPacketHandlers --> GatewayLobby : encode line and preview
    GatewayPacketHandlers --> GatewayWorldEntry : encode world messages
    GatewayLobby --> CharacterPreview : original-client projection
    GatewayWorldEntry --> CharacterPreview : world-load projection
    NativeAppCodecs ..> ServerMessage : typed outbound dispatch

    note for LobbyPacketHandler "Current code owns lobby orchestration, including character persistence coordination and online entry decisions."
    note for NativeAppCodecs "Owns command IDs, lengths, offsets, byte order, VN2 and route framing."
    note for IClientRequest "GmsCreateCharRequest retains Reserved without inferred meaning."
```

## 主要调用路径

线路入口由 `LocalLineHost` 与 `LineProtocol` 校验并解出选线数据，成功后客户端携带票据连接 `NativeGatewayHost`。传输帧和可靠通道由 `NativeTransport` 处理，`NativeAppCodecs` 将应用字节解成请求 record。

登录请求由 `GatewayPacketHandlers` 分发到 `LobbyPacketHandler`。Gateway 将账号和角色用例交给 Runtime 的 `CharacterDirectory`，该服务通过 `OfflineControlPlane` 查询归属和存档。创角由该服务分配角色号，调用 Server 装配的 `NewCharacterSetup` 生成初始存档，再提交控制面并返回 `CharacterCreation`。`OfflineCharacters` 保留为既有调用者的兼容门面。线路列表和角色预览以消息 record 交给 `GatewayLobby` 编码。预览投影由 Gameplay 的 `CharacterPreview` 执行，存档字段和线路位置由 Persistence 的 `SaveDocument`、`SavedLocation` 读取。

选角与选线校验后，开始游戏确认由 `LobbyPacketHandler` 调用 Runtime 的 `OnlineGame.Resume` 或 `Enter`。Runtime 返回世界消息和存档快照，Gateway 依客户端类型组合顺序并编码进图消息。返回选角请求同样由 Gateway 分发到 `OnlineGame.RequestExit`，成功退场的投递由 Gateway 清理连接选中状态，并按原版顺序发送退场通知和大厅成功回复。

## 边界与证据

Gateway 保留线路与世界传输、握手和可靠通道、应用协议编解码、连接及会话绑定、按类型分发、目标客户端消息投影与发送顺序。账号映射、角色归属读取、角色号分配、创角初始化与创建提交已由 Runtime 的 `CharacterDirectory` 承担。`LobbyPacketHandler` 仍负责大厅协议状态机和消息顺序，并协调选角、线路选择与进退场调用。Runtime 不引用 Gateway。没有新增项目。

创角请求中的 `Reserved` 是具名原值，业务不解释。传输字段、编码和偏移仍由 Gateway 的协议边界管理。

登录至进图、原版创角和同连接重选人物已有 2026-12-17 问道 95 客户端实测记录，参见 [迁移检查](migration-checks.md) 与 [协议清单](native-client-protocol.md)。本批把角色目录和创角提交用例迁入 Runtime，协议字节行为未变。
