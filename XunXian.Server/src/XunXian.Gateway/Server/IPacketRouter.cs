using XunXian.Gateway.Session;
using XunXian.Gateway.Transport;

namespace XunXian.Gateway.Server;

public interface IPacketRouter
{
    bool TryDispatch(IGatewaySession session, GatewayFrame frame);
}
