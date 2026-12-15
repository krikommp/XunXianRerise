namespace XunXian.Gateway.Session;

public enum GatewaySessionStage
{
    Connected,
    Authenticated,
    Lobby,
    InScene,
    Disconnected
}

public interface IGatewaySession
{
    ulong SessionId { get; }
    GatewaySessionStage Stage { get; }
    void AdvanceStage(GatewaySessionStage nextStage);
}
