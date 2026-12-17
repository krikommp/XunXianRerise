namespace XunXian.Protocol;

public interface IClientRequest;
public interface ILobbyRequest : IClientRequest;
public sealed record ListLines : ILobbyRequest;
public sealed record CharacterInfo : ILobbyRequest;
public sealed record SelectLine(byte Line) : ILobbyRequest;
public sealed record StartGame : ILobbyRequest;
public sealed record ConfirmStart(int TransactionId) : ILobbyRequest;

public sealed record GmsLoginRequest(
    string Account,
    string Password,
    string AuthCode,
    byte[] Extension,
    string CharacterPasswordMd5,
    string UserInfo,
    bool NewVersion) : ILobbyRequest;
public sealed record GmsCreateCharRequest(string Name, byte Career, ushort Model, ushort Reserved, byte Line) : ILobbyRequest;
public sealed record GmsSelectCharRequest(long CharacterId, string CharacterPasswordMd5) : ILobbyRequest;
