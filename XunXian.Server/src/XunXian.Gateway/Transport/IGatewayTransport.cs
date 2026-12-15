namespace XunXian.Gateway.Transport;

public readonly record struct GatewayFrame(ushort Opcode, ReadOnlyMemory<byte> Payload);

public interface IGatewayTransport
{
    bool TryDecode(ReadOnlySpan<byte> input, out GatewayFrame frame, out int consumedBytes);
    int Encode(GatewayFrame frame, Span<byte> destination);
}
